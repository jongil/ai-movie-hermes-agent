"""셸 명령에서 협의 호출(`hermes -p <프로필> chat|-z`) 찾기 — shlex 토큰 단위.

정규식으로 명령 문자열을 훑으면 따옴표 안 프롬프트의 `;`·`-p`·`--help`에 속고, `timeout`·`bash -c`
같은 래퍼를 놓친다(리뷰 23dd387). 협의를 못 알아보면 정직한 답변에 고지가 잘못 붙으므로(1순위 피해)
인식은 넉넉하게, 단 `echo`·`grep` 같은 문자열 출력/검색 명령 안의 hermes는 제외한다.
"""
from __future__ import annotations

import os
import re
import shlex

PROFILE_NAMES = frozenset({"writer", "seo-director", "trend-researcher"})
_SEPARATORS = {";", "&", "&&", "|", "||", "(", ")", "\n"}
_TEXT_COMMANDS = {"echo", "printf", "grep", "egrep", "rg", "cat", "sed", "awk", "head", "tail",
                  "less", "ls", "find", "which", "type", "man"}
_SHELLS = {"bash", "sh", "zsh", "dash"}
# hermes 최상위·chat 옵션 중 값을 받는 것(hermes --help / chat --help, 2026-11-29)
_VALUE_OPTS = {"-m", "--model", "--provider", "-t", "--toolsets", "--resume", "--skills", "-s",
               "--image", "--max-turns", "--source", "-q", "--query"}
_ASK_OPTS = {"-z", "--oneshot"}
_PROFILE_OPTS = {"-p", "--profile"}
_MAX_DEPTH = 3


_CONTINUATION = re.compile(r"\\\r?\n")  # 백슬래시 줄 이어쓰기 "hermes -p writer \<개행> chat"


def _tokens(cmd: str) -> list[str] | None:
    cmd = _CONTINUATION.sub(" ", cmd)  # 줄 이어쓰기를 먼저 이어 붙여야 개행 → ";" 치환에 안 쪼개진다
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    lex.commenters = "#"
    try:
        return list(lex)
    except ValueError:  # 닫히지 않은 따옴표 등
        return None


def _segments(tokens: list[str]) -> list[list[str]]:
    segs, cur = [], []
    for tok in tokens:
        if tok in _SEPARATORS or set(tok) <= set(";&|()"):
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(tok.lstrip("$") if tok.startswith("$") and len(tok) > 1 else tok)
    if cur:
        segs.append(cur)
    return segs


def _is_hermes(tok: str) -> bool:
    return os.path.basename(tok) == "hermes"


def _parse_hermes_args(args: list[str]) -> str | None:
    """hermes 뒤 인자에서 협의 프로필(없으면 None). argparse처럼 마지막 -p가 이긴다."""
    profile, subcommand, ask, i = None, None, False, 0
    while i < len(args):
        tok = args[i]
        if tok in ("-h", "--help"):
            return None
        if tok in _PROFILE_OPTS and i + 1 < len(args):
            profile, i = args[i + 1], i + 2
            continue
        if tok.startswith(("-p=", "--profile=")):
            profile, i = tok.split("=", 1)[1], i + 1
            continue
        if tok.startswith("-p") and tok[2:] in PROFILE_NAMES:  # argparse 붙여쓰기 "-pwriter"
            profile, i = tok[2:], i + 1
            continue
        if tok in _ASK_OPTS:
            ask, i = True, i + 2  # 다음 토큰은 프롬프트
            continue
        if tok.startswith("--oneshot="):
            ask, i = True, i + 1
            continue
        if tok in _VALUE_OPTS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if subcommand is None:
            subcommand = tok
        i += 1
    # -z는 최상위 옵션이라 서브커맨드(setup 등)와 함께면 한 번 묻기가 아니다
    if profile in PROFILE_NAMES and (subcommand == "chat" or (ask and subcommand is None)):
        return profile
    return None


def _from_segment(seg: list[str], depth: int) -> set[str]:
    if not seg or os.path.basename(seg[0]) in _TEXT_COMMANDS:
        return set()
    if os.path.basename(seg[0]) in _SHELLS and depth < _MAX_DEPTH:
        for j, tok in enumerate(seg[1:], 1):
            if tok.startswith("-") and "c" in tok[1:] and j + 1 < len(seg):
                return profiles_in_command(seg[j + 1], depth + 1)
    found = set()
    for k, tok in enumerate(seg):  # 래퍼(timeout·sudo·env·docker exec …) 뒤의 hermes도 찾는다
        if _is_hermes(tok):
            profile = _parse_hermes_args(seg[k + 1:])
            if profile:
                found.add(profile)
    return found


def profiles_in_command(cmd: str, depth: int = 0) -> set[str]:
    """셸 명령 문자열에서 실제로 실행되는 협의 호출의 프로필 집합."""
    if not isinstance(cmd, str) or not cmd.strip():
        return set()
    tokens = _tokens(cmd)
    if tokens is None:
        return set()
    found: set[str] = set()
    for seg in _segments(tokens):
        found |= _from_segment(seg, depth)
    return found
