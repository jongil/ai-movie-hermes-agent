#!/usr/bin/env python3
"""pre_llm_call shell hook — 슬랙 대본 생성요청을 결정론적으로 제작 큐에 등록.

hermes `pre_llm_call` 페이로드(stdin JSON)를 받아, intent regex로 "대본 생성요청"을
판정하면 `topic_queue`에 등록(side-effect)하고 `{"context":...}`로 디렉터 답변을
유도한다(본문 직접작성 금지). 비매칭/상담성/진행상황 질문 → 빈 출력(no-op).

등록은 LLM 판단 **밖**의 결정론 side-effect다 — 프롬프트-only 라우팅 실패
([[plans/20260616-2224-slack-script-route-to-v1writer]] live-NEGATIVE)를 회피한다.
배선: config.yaml `hooks.pre_llm_call` → 이 스크립트, headless consent = `hooks_auto_accept: true`.
페이로드 필드: `extra.{user_message, is_first_turn, conversation_history}`.
`user_message`엔 `[sender]` 접두가, 스레드 댓글이면 그 앞에 `[Replying to: "..."]`가 붙는다.

2026-11-29 회귀 수정: 예전엔 `is_first_turn`일 때만 판정해서, 스레드 댓글로 온
"…대본을 써주세요"가 조용히 무시됐다. 이제 모든 턴을 판정하되, 오등록을 막으려고
①명시적 요청형(생성동사+요청어미)만 인정하고 부정형·의무형은 제외하며
②주제는 **따옴표로 명시된 것만** 쓴다: 현재 메시지의 따옴표, 또는 "지금까지 조사한 내용"
같은 지시어 요청이면 앞 user 메시지의 따옴표. 없으면 등록하지 않고 되묻는다.
(자유 문장에서 주제를 잘라내는 방식은 "대본 하나 써줘"→"하나"처럼 엉뚱한 주제를
실제 제작에 넣어 폐기했다.) ③진행 중인 같은 주제는 다시 등록하지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Callable

_HERE = os.path.dirname(os.path.abspath(__file__))
# siasa/orchestrator → repo/db/topics (cron_produce.py와 동일 import 패턴)
sys.path.insert(0, os.path.join(_HERE, "..", "..", "db", "topics"))
_HOME = Path(_HERE).parent.parent  # 컨테이너에선 /opt/data (HERMES_HOME)

_REPLY_PREFIX = re.compile(r'^\s*\[Replying to:\s*(?:"[^"]*"|[^\]]*)\]\s*')
_SENDER = re.compile(r"^\s*\[[^\]]*\]\s*")
_CONSULT = re.compile(r"(어때|어떨까|어떻게\s*생각|괜찮|추천|의견|방향|조언|좋을까|좋을지)")
_HAS_SCRIPT = re.compile(r"대본")
# 명시적 요청형만 인정: 생성동사 + 요청어미가 **문장 끝**에 와야 한다.
# "작성이 가능한가요?", "확인 부탁"(생성동사 없음)은 물론, 요청 어미 뒤에 말이 더 붙는
# 전언·과거·취소("써달라고 한 거 어떻게 됐어요?", "써줘라고 하면 되나요", "써줘 취소해줘")도 제외된다.
_VERB = r"(써|쓰|작성|제작|만들어)\s*(해\s*)?"
_END_REQ = r"(줘|주세요|주십시오|주라|달라|부탁\S*)"
# 물음표로 끝나도 요청인 공손형("써줄래?", "써줄 수 있나요?")
_END_ASK = r"(줄래|주실래|주시겠어요|주시겠습니까|줄\s*수\s*있\S*|주실\s*수\s*있\S*)"
_TAIL = r"\s*요?[\s.!~ㅋㅎㅠㅜ^]*$"
_FINAL_REQ = re.compile(_VERB + "(" + _END_REQ + "|" + _END_ASK + ")" + _TAIL)
_FINAL_ASK = re.compile(_VERB + _END_ASK + _TAIL)
_ANY_REQ = re.compile(_VERB + "(" + _END_REQ + "|" + _END_ASK + ")")
_SENTENCES = re.compile(r"[^.!?\n]+[.!?]*")
# 부정형("쓰지 마세요", "만들지 말고", "안 써줘도 돼"), 의무형("써줘야 하는데"), 취소·대체("취소", "그만", "말고")
_NEGATION = re.compile(
    r"(쓰|써|만들|작성|제작)\S*지\s*(마|말|않)"
    r"|안\s*(써|쓰|만들|작성|제작)"
    r"|(써|만들어|작성해|제작해)\s*(줘|주)(도|야)"
    r"|취소|그만|말고"
)
# 지시어 요청이 앞 대화에서 주제를 가져올 때 건너뛸 메시지(정정·검토·취소)
_HISTORY_SKIP = re.compile(r"(아니|틀렸|틀린|말고|취소|그만|검토|수정|확인)")
# 긴 붙여넣기는 요청이 아니다. 정규식 비용 상한 역할도 한다.
_MAX_MSG_LEN = 2000
# 앞 대화를 가리키는 요청: 메시지 자체엔 주제가 없다. ("다시"는 주제를 가리키지 않아 제외)
_ANAPHORA = re.compile(
    r"(지금까지|해당|앞서|앞의|위에서|위\s*내용|위\s*정보|이\s*내용|그\s*내용|이\s*정보|그\s*정보|"
    r"이\s*주제|그\s*주제|조사한|말한|말씀|얘기한|이야기한|아까|방금|저번|이전|"
    r"이걸|그걸|이거|그거|이것|그것|이대로|그대로)"
)
# 여닫는 따옴표가 짝을 이뤄야 한다(닫는 따옴표와 다음 여는 따옴표 사이를 주제로 오인하지 않게).
_QUOTED = re.compile(r"“([^”\n]+)”|\"([^\"\n]+)\"|‘([^’\n]+)’|「([^」\n]+)」|『([^』\n]+)』")
_MIN_TOPIC_LEN = 2
_MAX_TOPIC_LEN = 60
_ACTIVE_STATUS = {"pending", "in_progress"}

AddTopic = Callable[..., dict]
LoadQueue = Callable[[], list]


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s or "").strip()


def _strip_sender(msg) -> str:
    if not isinstance(msg, str):
        return ""
    text = _REPLY_PREFIX.sub("", _nfc(msg))
    return _SENDER.sub("", text).strip()


def _has_final_request(msg: str) -> bool:
    """어느 한 문장이라도 요청 어미로 끝나면 True."""
    for m in _SENTENCES.finditer(msg):
        sent = m.group(0).strip()
        if sent.endswith("?"):
            if _FINAL_ASK.search(sent.rstrip("? ")):
                return True
        elif _FINAL_REQ.search(sent):
            return True
    return False


def _is_generation(msg: str) -> bool:
    if _CONSULT.search(msg) or _NEGATION.search(msg):
        return False  # 상담성은 디렉터 chat에 맡김, 부정형·취소는 요청이 아님
    return bool(_HAS_SCRIPT.search(msg) and _has_final_request(msg))


def _quoted(msg: str) -> str:
    """짝이 맞는 첫 따옴표 주제(너무 짧은 건 건너뛴다)."""
    for m in _QUOTED.finditer(msg):
        text = next((g for g in m.groups() if g is not None), "").strip()
        if _is_topic_like(text):
            return text
    return ""


def _is_topic_like(text: str) -> bool:
    """길이 범위 안이고, 따옴표·요청 문구("대본 써줘" 자체)가 섞이지 않은 것만 주제로 본다."""
    if not (_MIN_TOPIC_LEN <= len(text) <= _MAX_TOPIC_LEN):
        return False
    if any(q in text for q in "“”\"‘’「」『』"):
        return False
    return not (_HAS_SCRIPT.search(text) or _ANY_REQ.search(text))


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict)]
        return " ".join(p for p in parts if isinstance(p, str))
    return ""


def _topic_from_history(history, current: str) -> str:
    """가장 최근 user 메시지부터 따옴표 주제를 찾는다(assistant 발화는 쓰지 않는다)."""
    if not isinstance(history, list):
        return ""
    for item in reversed(history):
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        text = _strip_sender(_content_text(item.get("content")))
        if not text or text == current or len(text) > _MAX_MSG_LEN:
            continue
        if _HISTORY_SKIP.search(text):
            continue  # 정정·검토·취소 메시지의 따옴표는 주제가 아니다
        topic = _quoted(text)
        if topic:
            return topic
    return ""


def _resolve_topic(msg: str, history) -> str:
    quoted = _quoted(msg)
    if quoted:
        return quoted
    if _ANAPHORA.search(msg):
        return _topic_from_history(history, msg)
    return ""  # 따옴표 주제가 없으면 추측하지 않는다(되묻기)


def _find_active(topic: str, load_queue: LoadQueue | None) -> dict | None:
    if load_queue is None:
        return None
    try:
        records = load_queue()
    except Exception:
        return None  # 큐 조회 실패는 중복검사만 건너뛴다(등록은 진행)
    for rec in records or []:
        if (isinstance(rec, dict) and rec.get("status") in _ACTIVE_STATUS
                and _nfc(str(rec.get("topic", ""))) == _nfc(topic)):
            return rec
    return None


def _ctx(text: str) -> str:
    return json.dumps({"context": text}, ensure_ascii=False)


def _ask_topic_ctx() -> str:
    return _ctx("[시스템] 사용자가 대본 생성을 요청했으나 따옴표로 명시된 주제가 없어 제작 큐에 "
                "등록하지 않았다. 주제를 따옴표로 감싸 다시 요청해 달라고 한 줄로 안내하라 "
                "(예: “전세사기 특별법” 대본 써줘). "
                "진행 중·완료라고 말하지 말고, 직접 대본을 쓰지 말 것.")


def _duplicate_ctx(rec: dict, topic: str) -> str:
    return _ctx(f"[시스템] '{topic}'은(는) 이미 제작 큐에 있다(id={rec.get('id')}, "
                f"상태={rec.get('status')}). 새로 등록하지 않았다. 사용자에게 이 id와 상태만 "
                f"알려라. 완료됐다고 말하지 말고, 직접 대본을 쓰지 말 것.")


def _enqueued_ctx(rec: dict, topic: str) -> str:
    return _ctx(
        f"[시스템] 사용자의 대본 생성요청을 제작 큐에 등록함(id={rec.get('id')}, 주제: {topic}). "
        f"지금 상태는 pending(아직 시작 전)이고, 15분마다 도는 cron이 차례로 집어 가서 제작한다. "
        f"사용자에게: 큐 등록 완료(id={rec.get('id')})와, 완료되면 산출물이 workspace/episodes/에 "
        f"저장됨을 간단히 알려라. '제작이 시작됐다', '진행 중', '공정에 들어갔다'고 말하지 말 것. "
        f"본문 대본을 직접 쓰지 말 것.")


def process_payload(payload, add_topic: AddTopic, load_queue: LoadQueue | None = None) -> str:
    """순수함수: 페이로드 + add_topic(콜러블) → stdout 문자열.

    add_topic(topic, angle="", type="C") -> dict(id 포함). load_queue() -> 큐 레코드 목록
    (중복검사용, 생략 시 검사 안 함). 테스트는 stub 주입.
    """
    extra = payload.get("extra") if isinstance(payload, dict) else None
    if not isinstance(extra, dict):
        extra = payload if isinstance(payload, dict) else {}
    msg = _strip_sender(extra.get("user_message"))
    if not msg or len(msg) > _MAX_MSG_LEN or not _is_generation(msg):
        return ""
    topic = _resolve_topic(msg, extra.get("conversation_history"))
    if not topic:
        return _ask_topic_ctx()
    active = _find_active(topic, load_queue)
    if active is not None:
        return _duplicate_ctx(active, topic)
    try:
        rec = add_topic(topic, angle="", type="C")
    except Exception:
        return ""  # 등록 실패해도 디렉터 턴을 막지 않는다(no-op)
    return _enqueued_ctx(rec, topic)


def respond(payload, add_topic: AddTopic, load_queue: LoadQueue | None = None,
            home: Path | None = None) -> str:
    """생성요청이면 큐 등록 컨텍스트, 아니면 상태 질문일 때 실시간 상태 컨텍스트(status_context)."""
    out = process_payload(payload, add_topic, load_queue=load_queue)
    if out:
        return out
    import status_context  # noqa: E402 (지연 import: status_context가 이 모듈을 참조)
    return status_context.status_payload(payload, home or _HOME)


def _real_add_topic(topic, angle="", type="C"):
    import topic_queue  # noqa: E402 (런타임 path 주입 후 import)
    return topic_queue.add_topic(topic, angle=angle, type=type)


def _real_load_queue():
    import topic_queue  # noqa: E402
    return topic_queue.load_topics()


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception:
        print("")
        return 0
    try:
        out = respond(payload, _real_add_topic, load_queue=_real_load_queue)
    except Exception:
        out = ""
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
