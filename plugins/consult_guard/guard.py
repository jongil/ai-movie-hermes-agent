"""협의 결과 날조 판정 — 순수 함수(Hermes 의존 없음).

배경: SOUL·상태 훅 재측정(2026-11-29)에서 디렉터(gemma4)가 도구를 한 번도 호출하지 않고
"trend-researcher 협의 결과", "작가(writer) 의견"을 지어낸 답변이 상담 시나리오 5회 중 2회씩 나왔다.
협의를 했는지는 모델이 아니라 도구 호출 기록으로 판정한다.

- 협의 인정: 이름이 정확히 `terminal`인 도구로 `hermes -p <프로필> chat`을 실행해 성공한 경우.
  gemma4는 도구 이름을 `term`, `1834507025.terminal`처럼 깨뜨려 내는 일이 있는데, 그런 호출은
  실행되지 않으므로 협의로 치지 않는다.
- 이전 턴 협의도 인정: "앞서 writer가 제안한 대로"처럼 되짚는 건 정상이라, 세션 history에 남은
  협의 호출까지 합친다.
- 주장 판정: 프로필 이름이 결과·의견·제안 같은 보고 표현과 같은 문장에 있거나 "writer:" 같은
  라벨로 의견을 인용하면 주장으로 본다. "writer에게 물어보겠습니다" 같은 예정 문장과
  오류 설명 문장은 제외한다.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

PROFILES: dict[str, tuple[str, ...]] = {
    "writer": ("writer", "작가"),
    "seo-director": ("seo-director", "seo director", "seo 디렉터", "seo디렉터"),
    "trend-researcher": ("trend-researcher", "trend researcher", "트렌드 리서처", "트렌드리서처", "리서처"),
}
_CALL = re.compile(r"hermes\s+-p\s+(writer|seo-director|trend-researcher)\s+chat\b")
_REPORT = re.compile(r"(결과|따르면|의견|제안|분석|조언|답변|요약|진단|추천|협의|피드백|검토\s*내용|"
                     r"input|suggest|recommend|opinion|analy|feedback|propos|advice|insight)", re.I)
_FUTURE = re.compile(r"(겠습니다|겠어요|겠다|할게요|볼게요|드릴게요|할까요|볼까요|예정)")
# 오류 설명 속 언급("`writer` 단계에서 결과값을 받아오지 못함")은 협의 주장이 아니다
_FAILURE = re.compile(r"(오류|실패|에러|error|503|받아오지|못했|못함|못하)", re.I)
_PAST = re.compile(r"(결과|따르면|했습니다|였습니다|했다|했고|했으며|드렸|주었|줬)")
_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n+")
_MAX_TEXT = 20000


def _alias_pattern(alias: str) -> re.Pattern:
    # 영문 별칭은 단어 경계로(“writers”·“copywriter” 오인 방지), 한글은 그대로
    if alias.isascii():
        return re.compile(rf"(?<![a-z\-]){re.escape(alias)}(?![a-z\-])", re.I)
    return re.compile(re.escape(alias))


_ALIASES = {p: [_alias_pattern(a) for a in names] for p, names in PROFILES.items()}
# 라벨 인용: "**Trend Researcher:**", "작가(writer):", "[seo-director 의견]"
_LABEL_TAIL = re.compile(r"^[\s\)\]）*]*[:：]")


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
    return set(_CALL.findall(_command_of(args)))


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
            m = pat.search(sentence)
            if m:
                hits.append((profile, m))
                break
    return hits


def _is_claim(sentence: str, match: re.Match) -> bool:
    if _FAILURE.search(sentence):
        return False
    if _LABEL_TAIL.match(sentence[match.end():]):
        return True
    if not _REPORT.search(sentence):
        return False
    return not (_FUTURE.search(sentence) and not _PAST.search(sentence))


def claimed_profiles(text: Any) -> set[str]:
    """답변이 협의 결과를 보고한다고 주장하는 프로필 집합."""
    if not isinstance(text, str):
        return set()
    claims: set[str] = set()
    for sentence in _SENTENCE.split(text[:_MAX_TEXT]):
        for profile, m in _mentions(sentence):
            if _is_claim(sentence, m):
                claims.add(profile)
    return claims


def unbacked(text: Any, consulted: Iterable[str]) -> list[str]:
    """협의 기록 없이 주장한 프로필(정렬)."""
    return sorted(claimed_profiles(text) - set(consulted))


def notice(profiles: list[str]) -> str:
    names = ", ".join(profiles)
    return (f"\n\n※ 이번 대화에서 {names} 협의 호출 기록이 없습니다. "
            f"위의 {names} 의견은 디렉터가 직접 작성한 내용입니다.")


def guard_response(text: Any, consulted: Iterable[str]) -> str | None:
    """덧붙일 게 있으면 고지를 붙인 답변, 없으면 None(답변 무변경)."""
    missing = unbacked(text, consulted)
    if not missing:
        return None
    return text + notice(missing)
