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
①명시적 요청형(써줘/작성해주세요/…)만 인정하고 ②"지금까지 조사한 내용" 같은 지시어
요청은 앞 user 메시지의 따옴표 주제로 해석하며(없으면 되묻기) ③진행 중인 같은 주제는
다시 등록하지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from typing import Callable

_HERE = os.path.dirname(os.path.abspath(__file__))
# siasa/orchestrator → repo/db/topics (cron_produce.py와 동일 import 패턴)
sys.path.insert(0, os.path.join(_HERE, "..", "..", "db", "topics"))

_REPLY_PREFIX = re.compile(r'^\s*\[Replying to:\s*(?:"[^"]*"|[^\]]*)\]\s*')
_SENDER = re.compile(r"^\s*\[[^\]]*\]\s*")
_CONSULT = re.compile(r"(어때|어떨까|어떻게\s*생각|괜찮|추천|의견|방향|조언|좋을까|좋을지)")
_HAS_SCRIPT = re.compile(r"대본")
# 명시적 요청형만 인정: 생성동사 + 요청어미가 붙어 있어야 한다.
# "작성이 가능한가요?", "다 만들어졌어?", "확인 부탁"(생성동사 없음)은 제외된다.
_REQUEST_PHRASE = (
    r"(써|쓰|작성|제작|만들어)\s*(해\s*)?"
    r"(줘|주세요|주십시오|주실래|줄래|줄\s*수\s*있\S*|줄\s*수|달라|부탁\S*)"
)
_REQUEST = re.compile(_REQUEST_PHRASE)
# "쓰지 마세요", "만들지 말고" 같은 부정형은 생성요청이 아니다.
_NEGATION = re.compile(r"(쓰|써|만들|작성|제작)\S*지\s*(마|말)")
# 앞 대화를 가리키는 요청: 메시지 자체엔 주제가 없다. ("다시"는 주제를 가리키지 않아 제외)
_ANAPHORA = re.compile(
    r"(지금까지|해당|앞서|앞의|위에서|위\s*내용|위\s*정보|이\s*내용|그\s*내용|이\s*정보|그\s*정보|"
    r"이\s*주제|그\s*주제|조사한|말한|말씀|얘기한|이야기한|아까|방금|저번|이전|"
    r"이걸|그걸|이거|그거|이것|그것|이대로|그대로)"
)
# 주제 끝에 남는 조사("특별법으로", "금리에 대해"). 단독 "로"는 주제어("도로")를 깨므로 제외.
_TRAILING_PARTICLE = re.compile(r"\s*(으로|에\s*대해서?|에\s*대한|에\s*관해서?|에\s*관한)$")
# 여닫는 따옴표가 짝을 이뤄야 한다(닫는 따옴표와 다음 여는 따옴표 사이를 주제로 오인하지 않게).
_QUOTED = re.compile(r"“([^”\n]+)”|\"([^\"\n]+)\"|‘([^’\n]+)’|「([^」\n]+)」|『([^』\n]+)』")
_MIN_TOPIC_LEN = 2
_MAX_TOPIC_LEN = 60
# 주제 추출용 생성-토큰 제거(요청 어미 묶음 먼저). 단독 음절(써/쓰/줘)은 제거하지 않는다
# (주제어 예: "쓰레기 정책"의 오삭제 방지).
_GEN_TOKENS = re.compile(
    _REQUEST_PHRASE
    + r"|대본(을|를|은|는|이|가|으로)?|주제는|주제로|주제:|작성|제작|만들어|다시|좀|부탁\S*"
)
# 추출 결과가 문장 잔해(어미)로 끝나면 주제가 아니다 → 되묻는다.
_VERBAL_END = re.compile(r"(요|줘|세요|니다|까|니|해|라|고)$")
_ACTIVE_STATUS = {"pending", "in_progress"}

AddTopic = Callable[..., dict]
LoadQueue = Callable[[], list]


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s or "").strip()


def _strip_sender(msg: str | None) -> str:
    text = _REPLY_PREFIX.sub("", _nfc(msg or ""))
    return _SENDER.sub("", text).strip()


def _is_generation(msg: str) -> bool:
    if _CONSULT.search(msg) or _NEGATION.search(msg):
        return False  # 상담성은 디렉터 chat에 맡김, 부정형은 요청이 아님
    return bool(_HAS_SCRIPT.search(msg) and _REQUEST.search(msg))


def _valid_topic(topic: str) -> bool:
    return (_MIN_TOPIC_LEN <= len(topic) <= _MAX_TOPIC_LEN
            and not _VERBAL_END.search(topic))


def _quoted(msg: str) -> str:
    """짝이 맞는 첫 따옴표 주제(너무 짧은 건 건너뛴다)."""
    for m in _QUOTED.finditer(msg):
        text = next((g for g in m.groups() if g is not None), "").strip()
        if _MIN_TOPIC_LEN <= len(text) <= _MAX_TOPIC_LEN:
            return text
    return ""


def _extract_topic(msg: str) -> str:
    stripped = _GEN_TOKENS.sub(" ", msg)
    topic = re.sub(r"\s+", " ", stripped).strip(" ,.?!—-")
    topic = _TRAILING_PARTICLE.sub("", topic).strip()
    return topic if _valid_topic(topic) else ""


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
        if not text or text == current:
            continue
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
    return _extract_topic(msg)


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
    return _ctx("[시스템] 사용자가 대본 생성을 요청했으나 주제를 특정하지 못해 제작 큐에 "
                "등록하지 않았다. 어떤 주제로 만들지 따옴표로 한 줄만 되물어라. "
                "진행 중·완료라고 말하지 말고, 직접 대본을 쓰지 말 것.")


def _duplicate_ctx(rec: dict, topic: str) -> str:
    return _ctx(f"[시스템] '{topic}'은(는) 이미 제작 큐에 있다(id={rec.get('id')}, "
                f"상태={rec.get('status')}). 새로 등록하지 않았다. 사용자에게 이 id와 상태만 "
                f"알려라. 완료됐다고 말하지 말고, 직접 대본을 쓰지 말 것.")


def _enqueued_ctx(rec: dict, topic: str) -> str:
    return _ctx(
        f"[시스템] 사용자의 대본 생성요청을 제작 큐에 등록함(id={rec.get('id')}, 주제: {topic}). "
        f"cron 결정론 파이프가 백그라운드로 풀번들(분량 스캐폴딩+게이트)을 제작한다. "
        f"사용자에게: 큐 등록 완료(id={rec.get('id')})와 산출물이 workspace/episodes/에 "
        f"저장됨을 간단히 알려라. 본문 대본을 직접 쓰지 말 것.")


def process_payload(payload, add_topic: AddTopic, load_queue: LoadQueue | None = None) -> str:
    """순수함수: 페이로드 + add_topic(콜러블) → stdout 문자열.

    add_topic(topic, angle="", type="C") -> dict(id 포함). load_queue() -> 큐 레코드 목록
    (중복검사용, 생략 시 검사 안 함). 테스트는 stub 주입.
    """
    extra = payload.get("extra") if isinstance(payload, dict) else None
    if not isinstance(extra, dict):
        extra = payload if isinstance(payload, dict) else {}
    msg = _strip_sender(extra.get("user_message"))
    if not msg or not _is_generation(msg):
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
        out = process_payload(payload, _real_add_topic, load_queue=_real_load_queue)
    except Exception:
        out = ""
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
