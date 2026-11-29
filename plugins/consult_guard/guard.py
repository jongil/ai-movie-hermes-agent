"""협의 결과 날조 판정 — 순수 함수(Hermes 의존 없음).

배경: SOUL·상태 훅 재측정(2026-11-29)에서 디렉터(gemma4)가 도구를 한 번도 호출하지 않고
"trend-researcher 협의 결과", "작가(writer) 의견"을 지어낸 답변이 상담 시나리오 5회 중 2회씩 나왔다.
협의를 했는지는 모델이 아니라 도구 호출 기록으로 판정한다.

- 협의 인정(commands.py): 이름이 정확히 `terminal`인 도구로 `hermes … -p <프로필> chat|-z`를 실행해
  성공한 경우. gemma4가 깨뜨려 낸 도구 이름(`term`, `1834507025.terminal`)은 Hermes가 고치지 못해
  실행되지 않으므로 협의로 치지 않는다.
- 이전 턴 협의도 인정: 세션 history에 남은 협의 호출까지 합친다("앞서 writer가 제안한 대로").
- 주장 판정: 가장 큰 피해는 정직한 답변에 고지가 잘못 붙는 것이라 **강한 신호만** 쓴다
  (사용자 결정 2026-11-29). "결과·의견·제안" 같은 약한 표현으로 판정하던 경로는 큐·상태 보고
  ("writer 처리 결과 done")에 계속 오탐을 내서 뺐다(리뷰 2차·4차).
  ① 라벨 인용("**Writer:**", "작가(writer) 의견:", "[seo-director 제안]")
  ② 이름 바로 뒤(16자 이내)의 명확한 과거 보고("와 협의한 결과", "에게 물어보니", "가 알려준",
     "'s input", "가 제안했습니다")
  ③ "와 협의하여/협의해서 … 도출/결정/정리했습니다"(산출 동사 과거형, 예정 어미 없음)
  ④ 영어 "according to <이름>"
  단 ②~④는 부정("협의 없이"), 가능·제안("~할 수 있습니다", "원하시면"), 질문, 사용자 말 인용,
  오류 설명, 큐·산출물·상태 문맥(큐·등록·파일·경로·pending·done) 문장이면 제외한다. 접미어 없는
  "이름:" 라벨은 본문이 10자 이상이고 상태 문맥이 아닐 때만 인정한다("writer: done" 제외).
- 알려진 한계: Hermes 컨텍스트 압축은 session_id를 새로 만든다(conversation_compression.py). 압축이
  일어난 턴이나, 압축으로 history의 tool_calls가 요약된 뒤 예전 협의를 되짚는 답변에는 고지가 잘못 붙을
  수 있다. 같은 턴에 타임아웃(status=error)으로 끝난 협의도 그 턴에는 인정하지 않는다.
- 고지 문구는 사실만 말한다: "※ 이번 대화에서 writer 호출 기록은 없습니다." 판정이 틀려도 참인 문장이다
  (리뷰 5회 중 3회가 합성 문장 오탐이라 사용자가 결정, 2026-11-29). 대신 "writer의 의견을 바탕으로 정리했습니다" 같은 약한 날조는 놓친다.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from .commands import profiles_in_command

PROFILES: dict[str, tuple[str, ...]] = {
    "writer": ("writer", "작가"),
    "seo-director": ("seo-director", "seo director", "seo 디렉터", "seo디렉터"),
    "trend-researcher": ("trend-researcher", "trend researcher", "트렌드 리서처", "트렌드리서처", "리서처"),
}
_WINDOW = 16
_MARKUP = re.compile(r"[*`\[\]_#>]")
_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n+")
_MAX_TEXT = 20000
_MAX_SENTENCE = 2000   # 한 문장 판정 길이 상한(긴 무개행 텍스트 대비)
_MAX_MENTIONS = 20     # 한 문장에서 볼 이름 언급 상한
# 개행을 뺀 모든 공백(\r, \x0c, \u2003 …)을 공백 하나로. 이후 정규식은 공백을 " ?" 하나로만 다룬다.
# 연속된 \s*가 겹치면 공백이 길 때 3제곱 백트래킹이 난다(리뷰 6·7차). 목록이 아니라 구조로 막는다
_SPACES = re.compile(r"[^\S\n]+")
_LABEL_SCAN = 80  # 라벨·머리말은 이름 뒤 이 길이만 본다

# 라벨: 이름 (괄호 별칭)? (의견|생각…)? 뒤에 콜론. 접미어가 있으면 강한 라벨
_LABEL = re.compile(r"^ ?(?:\([^)]{0,30}\) ?)?(?:(?P<suffix>'s \w+|의견|생각|판단|제안|피드백|조언|분석|"
                    r"보고|input|view|opinion|take|feedback) ?)?[:：](?P<body>.*)$", re.I)
# 머리말: "[seo-director 제안]", "seo-director's input" 처럼 이름+보고 명사만 있는 줄
_HEADER = re.compile(r"^ ?(?:\([^)]{0,30}\) ?)?(?:'s )?(?:의견|제안|피드백|조언|분석|input|"
                     r"opinion|feedback|suggestions?) ?$", re.I)
# 이름 바로 뒤 보고 표현. strong = 과거 사실 보고(예정 어미가 있어도 주장)
_STRONG = re.compile(r"(협의한|협의\s*결과|협의를\s*통해|논의한|상의했|상의한|따르면|물어봤|물어본|물어보니|"
                     r"알려준|알려줬|말했|말하길|라고\s*(?:했|합니다|하네요)|다고\s*했|래요|답변이\s*왔|"
                     r"골라\s*줬|제안했|추천했|'s\s+input|says|said|told|responded|replied)", re.I)
# "와 협의하여 … 도출했습니다": 협의로 무언가를 만들어 냈다는 과거 보고만. 예정 어미가 있으면 제외
_CONSULTED_VERB = re.compile(r"(협의하여|협의해서|협의해)")
_OUTPUT_PAST = re.compile(r"(도출|결정|정리|확정|선정|구성|선택)(했|하였)")
# 큐·산출물·상태 문맥("writer: done", "협의하여 큐에 등록했습니다", "알려준 경로에 저장")은 보고가 아니다
_STATUS_CTX = re.compile(r"(큐|등록|넣었|저장|파일|경로|대기|완료|생성|작성\s*중|진행\s*중|처리\s*중|검수|"
                         r"\d+\s*/\s*\d+|pending|done|queued|queue|in_progress|error|status|성공)", re.I)
_LABEL_MIN_BODY = 10  # 접미어 없는 "이름:" 라벨은 본문이 이 길이 이상일 때만 인용으로 본다
# 대괄호 머리말 "[seo-director 제안]", "[트렌드 리서처 의견]" — 마크업 제거 전에 본다
_BRACKET = re.compile(r"\[([^\]\n]{1,40})\]")
_ACCORDING = re.compile(r"according\s+to\s*$", re.I)
_NEGATION = re.compile(r"(없이|없었|없습니다|없어요|없음|않았|않고|않은|없어서|(?<![가-힣])안\s*했|하지\s*않|아직|생략|"
                       r"\bnot\b|\bno\b|without|nothing|never|\bnone\b)", re.I)
_OFFER = re.compile(r"(수\s*있|원하시|원하면|원한다면|필요하면|필요하시면|필요할\s*때|담당|역할|하려면|구하려면|받으려면|"
                    r"보시려면|보려면|싶으시면|요청하세요|말씀해|"
                    r"\bcan\b|\bcould\b|\bwould\b|if\s+you)", re.I)
_USER_QUOTE = re.compile(r"(사용자|말씀하신|요청하신|원하신다고|물어보셨|질문하신)")
_QUESTION = re.compile(r"(\?|나요|까요|습니까)\s*$")
# 예정·조건·대기("작성하면 결과를 알려드립니다", "결과를 기다리는 중", "제안 받을게요")
_FUTURE = re.compile(r"(겠습니다|겠어요|겠다|ㄹ게요|할게요|볼게요|드릴게요|받을게요|예정|하면|되면|끝나면|"
                     r"나오면|완성하면|기다리|대기\s*중|알려드|안내드|will\b|going\s+to)", re.I)
# 오류 설명 속 언급("`writer` 단계에서 결과값을 받아오지 못함")은 협의 주장이 아니다
_FAILURE = re.compile(r"(오류|실패|에러|error|503|받아오지|못했|못함|못하)", re.I)


def _alias_pattern(alias: str) -> re.Pattern:
    # 영문 별칭은 단어 경계로(“writers”·“copywriter” 오인 방지), 한글은 그대로
    if alias.isascii():
        return re.compile(rf"(?<![a-z\-]){re.escape(alias)}(?![a-z\-])", re.I)
    return re.compile(re.escape(alias))


_ALIASES = {p: [_alias_pattern(a) for a in names] for p, names in PROFILES.items()}


def _command_of(args: Any) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return ""
    if isinstance(args, dict):
        cmd = args.get("command")
        return cmd if isinstance(cmd, str) else ""
    return ""


def consulted_from_tool(tool_name: Any, args: Any, status: Any = "ok") -> set[str]:
    """post_tool_call 한 건에서 협의한 프로필 집합."""
    if tool_name != "terminal" or status not in (None, "", "ok"):
        return set()
    return profiles_in_command(_command_of(args))


def consulted_from_history(messages: Any) -> set[str]:
    """세션 history(assistant tool_calls)에서 협의한 프로필 집합. 결과 성공 여부는 따지지 않는다."""
    found: set[str] = set()
    if not isinstance(messages, list):
        return found
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict):
                found |= consulted_from_tool(fn.get("name"), fn.get("arguments"))
    return found


def _mentions(sentence: str) -> list[tuple[str, re.Match]]:
    hits = []
    for profile, patterns in _ALIASES.items():
        for pat in patterns:
            hits.extend((profile, m) for m in pat.finditer(sentence))
    return sorted(hits, key=lambda h: h[1].start())[:_MAX_MENTIONS]


def _is_label_claim(after: str) -> bool:
    if len(after) <= _LABEL_SCAN and _HEADER.match(after):
        return True
    label = _LABEL.match(after[:_LABEL_SCAN])
    if not label:
        return False
    body = label.group("body").strip()
    # 접미어("의견:")·괄호 별칭("작가(writer):")·빈 본문(다음 줄에 인용이 오는 머리말 줄)은 인용 라벨
    if label.group("suffix") or after.lstrip().startswith("(") or not body:
        return True
    # "writer: done", "작가: 대기 중" 같은 상태 표시는 제외
    return len(body) >= _LABEL_MIN_BODY and not _STATUS_CTX.search(body) and not _FAILURE.search(body)


def _is_claim(sentence: str, match: re.Match) -> bool:
    after = sentence[match.end():]
    if _is_label_claim(after):
        return True
    if _FAILURE.search(sentence) or _NEGATION.search(sentence) or _OFFER.search(sentence):
        return False
    if _USER_QUOTE.search(sentence) or _QUESTION.search(sentence.strip()) or _STATUS_CTX.search(sentence):
        return False
    window = after[:_WINDOW]
    if _STRONG.search(window) or _ACCORDING.search(sentence[:match.start()]):
        return True
    return bool(_CONSULTED_VERB.search(window) and _OUTPUT_PAST.search(sentence)
                and not _FUTURE.search(sentence))


def claimed_profiles(text: Any) -> set[str]:
    """답변이 협의 결과를 보고한다고 주장하는 프로필 집합."""
    if not isinstance(text, str):
        return set()
    claims: set[str] = set()
    text = _SPACES.sub(" ", text[:_MAX_TEXT])
    for inner in _BRACKET.findall(text):
        inner = _SPACES.sub(" ", _MARKUP.sub("", inner))
        for profile, m in _mentions(inner):
            if _HEADER.match(inner[m.end():]):
                claims.add(profile)
    for raw in _SENTENCE.split(text):
        sentence = _SPACES.sub(" ", _MARKUP.sub("", raw))[:_MAX_SENTENCE]  # 마크업 제거 뒤 공백 재정규화
        for profile, m in _mentions(sentence):
            if profile not in claims and _is_claim(sentence, m):
                claims.add(profile)
    return claims


def unbacked(text: Any, consulted: Iterable[str]) -> list[str]:
    """협의 기록 없이 주장한 프로필(정렬)."""
    return sorted(claimed_profiles(text) - set(consulted))


def notice(profiles: list[str]) -> str:
    """사실만 말한다(사용자 결정 2026-11-29). 판정이 틀려도 문구 자체는 항상 참이다."""
    return f"\n\n※ 이번 대화에서 {', '.join(profiles)} 호출 기록은 없습니다."


def guard_response(text: Any, consulted: Iterable[str]) -> str | None:
    """덧붙일 게 있으면 고지를 붙인 답변, 없으면 None(답변 무변경)."""
    missing = unbacked(text, consulted)
    if not missing:
        return None
    return text + notice(missing)
