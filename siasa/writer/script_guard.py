"""시사베테랑 대본 후처리 가드 — 결정론적 안전망(클로징 절단·퇴화/형식 검사).

파인튜닝은 형식을 학습했지만 샘플링 변동으로 분량/종료/퇴화가 불안정하다.
이 모듈은 생성 산출물을 발행 가능 형태로 다듬고(finalize), 발행 가능 여부를 판정한다(is_publishable).
순수 함수 — 추론 백엔드(transformers/Ollama)와 독립. 재시도 루프는 호출측이 담당.

2026-11-29 화자 교체(임한수 → 이민수): LoRA는 임한수 코퍼스로 학습돼 옛 면책·옛 클로징을 그대로 낸다.
그래서 옛 클로징도 절단 앵커로 인식하고, 클로징 바로 앞의 옛 면책 줄을 벗긴 뒤 새 의식만 붙인다.
새 지침은 대본 안 면책을 두지 않는다(면책은 영상 설명란 고정 문구).
"""
from __future__ import annotations

import re
from collections import Counter

CLOSING = "복잡한 세상, 같이 제대로 읽어가요"
# 불변 마무리 의식 — 모델 의존 없이 결정론적으로 부착
CLOSING_PENULT = "저 이민수, 다음에도 우리 생활에 꼭 필요한 이야기 들고 찾아올게요."
CLOSING_RITUAL = CLOSING_PENULT + "\n" + CLOSING + "."

# 임한수 시기 의식 — LoRA 원출력 정리 + 과거 코퍼스 도구(build_corpus_index·baseline_profile) 판정용
LEGACY_CLOSING = "복잡한 세상, 제대로 읽어갑시다"
LEGACY_PENULT = "나 임한수, 다음에 또 유익한 이야기 가지고 찾아뵙겠습니다."
_CLOSING_ANCHORS = (CLOSING, LEGACY_CLOSING)
_PENULTS = (CLOSING_PENULT, LEGACY_PENULT)

MIN_LEN = 3000
MAX_LEN = 7000
FENCE_RE = re.compile(r"^\s*```.*$", re.MULTILINE)
HEADER_RE = re.compile(r"(?m)^\s{0,3}#")
ARABIC_RE = re.compile(r"[0-9]")

# 아래 세 정규식은 꼬리 구역(_TAIL_ZONE_LINES)에서만 쓴다. 본문 중간 위반은 지우지 않는다.
# 문구 목록은 2026-11-29 GPU 실측 36후보의 LoRA 원출력 꼬리에서 모았다(fixture_lora_tails.txt).
# 클로징 직전에 모델이 붙이는 사인오프(정식·패러프레이즈·이름 변형 "나 임이/임선호…")
_SIGNOFF_RE = re.compile(
    r"(찾아뵙겠|읽어갑시다|찾아올게요|읽어가요|유익한 이야기\s*(?:를\s*)?가지고|임한수)"
    r"|^\s*감사합니다[.!]?\s*$"
)
# 옛 슬로건 변형("복잡한 세상, 제대로 알고 살아갑시다" 등). "복잡한 세상이지만 …" 본문 문장은 제외
_SLOGAN_RE = re.compile(r"^\s*복잡한 세상[, ][^.!?]*(?:갑시다|가자는 뜻입니다|마음으로)")
# 면책 문구(임한수 시기 의식 면책 + 그 변형 + 새 지침 면책 문구)
_TAIL_DISCLAIMER_RE = re.compile(
    r"전문가[는가] 아닙|바탕으로 (?:흐름을 )?정리한 (?:것|내용)|정리한 것일? ?뿐|판단은 여러분"
    r"|최종 (?:판단|결정)은|참고용|참고만 해|참고하실 뿐|전달할 뿐|옳다는 주장이 아닙"
    r"|권유가 아닙|투자를 권유|밝혀둡니다"
)
# 꼬리 구역 = 본문 끝의 비어 있지 않은 줄 수. 실측 면책은 끝에서 최대 다섯 줄 위에 있었다.
_TAIL_ZONE_LINES = 8


def _clean(text: str) -> str:
    return FENCE_RE.sub("", text).replace("�", "").strip()


def _first_anchor(text: str) -> tuple[int, str]:
    """가장 먼저 나오는 클로징 앵커(새·옛) 위치와 문구. 없으면 (-1, "")."""
    hits = [(text.find(a), a) for a in _CLOSING_ANCHORS if a in text]
    return min(hits) if hits else (-1, "")


def detect_degenerate(text: str) -> bool:
    """퇴화 감지: 연속 동일 줄 3회+ 또는 40자 윈도 4회+ 반복."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    run = 1
    for i in range(1, len(lines)):
        run = run + 1 if lines[i] == lines[i - 1] else 1
        if run >= 3:
            return True
    k = 20
    if len(text) > k:
        grams = Counter(text[i : i + k] for i in range(len(text) - k + 1))
        if grams.most_common(1)[0][1] >= 5:
            return True
    return False


def finalize_script(text: str, closing: str | None = None) -> str:
    """클로징 첫 등장 직후(문장부호 포함)에서 절단하고 코드펜스 줄을 제거.

    closing 미지정 시 새·옛 클로징 중 먼저 나오는 것을 앵커로 쓴다.
    클로징 미존재 시 펜스만 제거하고 그대로 반환(호출측이 재시도 판단).
    """
    cleaned = _clean(text)
    if closing is None:
        idx, closing = _first_anchor(cleaned)
    else:
        idx = cleaned.find(closing)
    if idx == -1:
        return cleaned
    end = idx + len(closing)
    if cleaned[end : end + 1] in (".", "。", "!", "?"):
        end += 1
    return cleaned[:end].strip()


def strip_closing_tail(text: str) -> str:
    """클로징/penult 의식(새·옛)을 본문에서 제거하고 순수 본문만 반환.

    finalize_script가 '클로징 직후 절단(유지)'인 반면, 이것은 '클로징 제거'다.
    """
    cleaned = _clean(text)
    idx, _ = _first_anchor(cleaned)
    if idx != -1:
        cleaned = cleaned[:idx]
    lines = cleaned.rstrip().splitlines()
    while lines and lines[-1].strip() in _PENULTS:
        lines.pop()
    return "\n".join(lines).rstrip()


_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _is_ritual_sentence(sentence: str) -> bool:
    return bool(_SIGNOFF_RE.search(sentence) or _SLOGAN_RE.search(sentence)
                or _TAIL_DISCLAIMER_RE.search(sentence))


def _strip_ritual_in_zone(lines: list[str]) -> list[str]:
    """끝 _TAIL_ZONE_LINES 줄 안에서 의식 문장만 뺀 새 줄 목록. 같은 줄의 본문 문장은 남긴다."""
    nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
    zone = set(nonempty[-_TAIL_ZONE_LINES:])
    out: list[str] = []
    for i, ln in enumerate(lines):
        if i not in zone:
            out.append(ln)
            continue
        sentences = [s for s in _SENT_SPLIT_RE.split(ln.strip()) if s.strip()]
        kept = [s for s in sentences if not _is_ritual_sentence(s)]
        if len(kept) == len(sentences):
            out.append(ln)
        elif kept:
            out.append(" ".join(kept))
    return out


def _collapse_blank_runs(lines: list[str]) -> list[str]:
    """줄을 뺀 자리에 생긴 연속 빈 줄을 하나로 줄이고 끝 빈 줄을 없앤다."""
    out: list[str] = []
    for ln in lines:
        if not ln.strip() and out and not out[-1].strip():
            continue
        out.append(ln)
    while out and not out[-1].strip():
        out.pop()
    return out


def _strip_tail_ritual_lines(body: str) -> str:
    """본문 끝 구역의 사인오프·옛 슬로건·면책 문장을 벗긴다.

    끝 _TAIL_ZONE_LINES 줄을 문장 단위로 보고 의식 문장만 뺀다(본문 문장은 남김).
    뺀 만큼 구역이 위로 올라가므로, 더 뺄 것이 없을 때까지 되풀이한다(멱등 보장).
    """
    lines = _collapse_blank_runs(body.rstrip().splitlines())
    while True:
        stripped = _collapse_blank_runs(_strip_ritual_in_zone(lines))
        if stripped == lines:
            return "\n".join(lines).rstrip()
        lines = stripped


def ensure_closing(text: str) -> str:
    """기존 클로징·사인오프·꼬리 면책(새·옛)을 모두 벗기고 불변 2줄 의식 1회만 재부착.

    클로징은 고정 의식이므로 모델 산출과 무관하게 결정론적으로 정확히 1회 보장한다.
    조기 반환 없이 항상 재구성 → 이중 사인오프(모델 자체 마무리 + 정식)도 단일화. 멱등.
    본문 중간의 신뢰도저하 문장은 지우지 않는다(quality_gate가 표면화).
    """
    body = _strip_tail_ritual_lines(strip_closing_tail(text))
    return (body + "\n\n" + CLOSING_RITUAL).strip()


def needs_retry(text: str, min_body: int = 3000) -> bool:
    """재생성 필요 신호: 본문(클로징 제외)이 너무 짧거나 퇴화.

    클로징 부착은 길이를 못 채우므로, 본문 자체가 부실하면 재시도해야 한다.
    """
    idx, _ = _first_anchor(text)
    body = text[:idx] if idx != -1 else text
    if len(body.strip()) < min_body:
        return True
    return detect_degenerate(text)


def format_violations(text: str) -> list[str]:
    """형식 위반 목록(보고용) — 빈 리스트 = 형식 통과."""
    issues: list[str] = []
    if ARABIC_RE.search(text):
        issues.append("arabic_digit")
    if HEADER_RE.search(text):
        issues.append("markdown_header")
    if "```" in text:
        issues.append("code_fence")
    return issues


def is_publishable(text: str, min_len: int = MIN_LEN, max_len: int = MAX_LEN,
                   closing: str = CLOSING) -> bool:
    """발행 가능 = 클로징 1회+ · 길이 범위 · 비퇴화 · 펜스/헤더 없음.

    기본(closing=CLOSING)은 새 컨벤션: 옛 클로징 잔존도 불가.
    과거 코퍼스 도구는 closing=LEGACY_CLOSING으로 임한수 시기 발행본을 판정한다.
    """
    if text.count(closing) < 1:
        return False
    if closing == CLOSING and LEGACY_CLOSING in text:
        return False
    if not (min_len <= len(text) <= max_len):
        return False
    if detect_degenerate(text):
        return False
    return "```" not in text and not HEADER_RE.search(text)
