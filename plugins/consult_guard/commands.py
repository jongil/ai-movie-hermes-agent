"""셸 명령에서 협의 호출(`hermes -p <프로필> chat|-z`) 찾기 — 엄격(shlex) ∪ 느슨(존재 확인).

정규식으로 명령 문자열을 훑으면 따옴표 안 프롬프트의 `;`·`-p`·`--help`에 속고, `timeout`·`bash -c`
같은 래퍼를 놓친다(리뷰 23dd387). 협의를 못 알아보면 정직한 답변에 고지가 잘못 붙으므로(1순위 피해)
인식은 넉넉하게 한다.

- strict: shlex 토큰 단위. `echo`·`grep` 안의 문자열, `--help`, 주석은 제외한다.
- loose: shlex가 실패하거나(heredoc 본문의 홀수 따옴표) 형태를 놓쳐도(`timeout 600 bash -c '…'`,
  백틱, `-r <세션>`), 같은 줄에 `hermes`·`-p <프로필>`·`chat|-z|--oneshot`이 함께 있으면 인정한다.
- 최종 = strict ∪ loose. 과하게 인정하면 고지를 하나 덜 붙일 뿐이지만, 놓치면 사실 고지
  ("호출 기록은 없습니다")가 거짓이 된다(리뷰 6·7차, 사용자 결정 2026-11-29).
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
_VALUE_OPTS = {"-m", "--model", "--provider", "-t", "--toolsets", "-r", "--resume", "--skills", "-s",
               "--image", "--max-turns", "--source", "-q", "--query"}
_ASK_OPTS = {"-z", "--oneshot"}
_PROFILE_OPTS = {"-p", "--profile"}
_MAX_DEPTH = 3
_MAX_CMD = 20000          # 판정할 명령 길이 상한
_MAX_HERMES_TOKENS = 50   # 한 조각/명령에서 볼 hermes 언급 상한(이차 시간 방지)
_LOOSE_WINDOW = 400
_LOOSE_HERMES = re.compile(r"(?<![\w-])hermes(?=[\s'\"`;)]|$)")
_LOOSE_PROFILE = re.compile(r"(?<![\w-])(?:-p|--profile)(?:\s+|=)?[\"']?(writer|seo-director|trend-researcher)(?![\w-])")
_LOOSE_MODE = re.compile(r"(?<![\w-])(?:chat|-z|--oneshot)(?!\w)")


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
    hermes_seen = 0
    for k, tok in enumerate(seg):  # 래퍼(timeout·sudo·env·docker exec …) 뒤의 hermes도 찾는다
        if _is_hermes(tok):
            hermes_seen += 1
            if hermes_seen > _MAX_HERMES_TOKENS:
                break
            profile = _parse_hermes_args(seg[k + 1:])
            if profile:
                found.add(profile)
    return found


def strict_profiles_in_command(cmd: str, depth: int = 0) -> set[str]:
    """shlex 토큰 단위로 실제 실행되는 협의 호출의 프로필 집합(못 읽으면 빈 집합)."""
    if not isinstance(cmd, str) or not cmd.strip():
        return set()
    tokens = _tokens(cmd[:_MAX_CMD])
    if tokens is None:
        return set()
    found: set[str] = set()
    for seg in _segments(tokens):
        found |= _from_segment(seg, depth)
    return found


def loose_profiles_in_command(cmd: str) -> set[str]:
    """같은 줄에 hermes·-p <프로필>·chat|-z가 함께 있으면 그 프로필(따옴표·래퍼 무시)."""
    if not isinstance(cmd, str):
        return set()
    text = _CONTINUATION.sub(" ", cmd[:_MAX_CMD])
    found: set[str] = set()
    for n, m in enumerate(_LOOSE_HERMES.finditer(text)):
        if n >= _MAX_HERMES_TOKENS:
            break
        line = text[m.end():m.end() + _LOOSE_WINDOW].split("\n", 1)[0]
        prof = _LOOSE_PROFILE.findall(line)
        if prof and _LOOSE_MODE.search(line):
            found.add(prof[-1])
    return found


def profiles_in_command(cmd: str, depth: int = 0) -> set[str]:
    """협의 호출의 프로필 집합 = strict ∪ loose."""
    return strict_profiles_in_command(cmd, depth) | loose_profiles_in_command(cmd)
