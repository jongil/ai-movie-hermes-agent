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

# 아래 정규식은 꼬리 구역(_TAIL_ZONE_LINES)의 **문장 하나 전체 모양**에만 맞춘다.
# 의식 단어("참고용"·"최종 결정은"·"임한수")가 들어간 정상 본문 문장은 지우지 않는다.
# 문구 목록은 2026-11-29 GPU 실측 36후보의 LoRA 원출력 꼬리에서 모았다(fixture_lora_tails.txt).
_END = r"[.!]?\s*$"
# 사인오프: 옛 화자 고유 어휘("찾아뵙겠", "나/저 임한수", "임한수였습니다")는 단독으로도 의식.
#   "임한수 의원은 …"처럼 이름만 나오는 본문 문장은 남긴다(quality_gate가 "임한수"를 표면화).
#   "… 이야기 … 찾겠습니다/찾아올게요", "다음에 또 뵙겠습니다", "들어주셔서 감사합니다", 단독 "감사합니다"
_SIGNOFF_RE = re.compile(
    r"찾아뵙겠|찾아뵐게"
    r"|(?:나|나는|저|저는)\s*임한수|임한수(?:였습니다|입니다)"
    # 새 화자 이름을 옛 사인오프 틀에 넣은 변형. 문장 모양 전체로만 맞춘다:
    #   단독 자기 이름 문장("나는 이민수였다", "지금까지 이민수였습니다"),
    #   이름 뒤 "다음에…" 사인오프("나 이민수, 다음에도 …").
    #   "저 이민수, 솔직히 놀랐습니다", "그 사람이 바로 이민수였다" 같은 본문은 남긴다
    r"|^\s*(?:지금까지\s*)?(?:나|나는|저|저는)?\s*이민수(?:였다|였습니다|입니다|이다)?" + _END
    + r"|^\s*(?:나|저)\s*이민수,\s*다음"
    # 화자 직분 맺음("나는 오늘도 내 자리에서 정보를 정리한다"). 서술어는 "정리"만
    r"|^\s*(?:나는|저는)\s*오늘도\s*(?:내|제)\s*자리에서[^.!?]*정리(?:한다|합니다|해요|하겠습니다)" + _END
    + r"|이야기[^.!?]*(?:찾아올게요|찾아오겠습니다|찾겠습니다)" + _END
    + r"|^\s*(?:다음에|다음 시간에|나중에)\s*(?:또\s*)?(?:뵙겠습니다|만나요|만나겠습니다)" + _END
    + r"|(?:들어주셔서|시청해\s*주셔서|봐주셔서)\s*감사합니다" + _END
    + r"|^\s*감사합니다" + _END
)
# 옛 슬로건 변형("복잡한 세상, 제대로 알고 살아갑시다", 반말 "…읽어나가자" 등)과 단독 "같이 읽어가요".
#   "복잡한 세상이지만 …", "복잡한 세상, … 차분한 마음으로 살펴보세요" 같은 본문 문장은 제외
_SLOGAN_RE = re.compile(
    r"^\s*복잡한 세상(?:[, ]|일수록)[^.!?]*"
    r"(?:갑시다|가자는 뜻입니다|겠다는 마음으로|읽어가요|읽어나가요|읽어(?:나)?가자[.!]?\s*$)"
    r"|^\s*(?:같이\s*)?(?:제대로\s*)?읽어가요" + _END
)
# 면책: 주어가 "오늘 한 이야기/드린 말씀"인 면책, 시청자에게 판단을 넘기는 맺음 문장, 화자 자기 면책
_TAIL_DISCLAIMER_RE = re.compile(
    r"^\s*오늘\s*(?:한|드린|말씀드린|이야기한|전해드린)?\s*(?:이야기|말씀|내용)[은는이가도]"
    r"[^.!?]*(?:참고(?:용|만|하실)|정리한 (?:것|내용)|판단은|주장이 아닙|권유가 아닙)"
    r"|^[^.!?]{0,15}(?:판단|결정)은\s*여러분[^.!?]*"
    r"(?:몫입니다|겁니다|거예요|하셔야 합니다|것이 맞습니다|스스로 하시는 것이 좋습니다)" + _END
    + r"|^\s*(?:저는|나는|제가)[^.!?]*(?:전문가[는가] 아(?:니|닙)|전달할 뿐)"
    r"|정리한 것일? ?뿐입니다" + _END
    + r"|참고만 해\s*주시기 바랍니다" + _END
    + r"|(?:라는|하라는) 권유가 아닙니다" + _END
    + r"|투자 권유가 아닙|투자를 권유하|밝혀둡니다" + _END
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


def _strip_ritual_in_zone(lines: list[str], removed: list[str]) -> list[str]:
    """끝 _TAIL_ZONE_LINES 줄 안에서 의식 문장만 뺀 새 줄 목록. 같은 줄의 본문 문장은 남긴다.

    뺀 문장은 removed에 순서대로 덧붙인다. 빈 줄 정리는 구역과 그 바로 앞 한 줄에만 한다.
    """
    nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
    if not nonempty:
        return []
    start = nonempty[-_TAIL_ZONE_LINES:][0]
    head, out = lines[:start], []
    for ln in lines[start:]:
        sentences = [s for s in _SENT_SPLIT_RE.split(ln.strip()) if s.strip()]
        kept = [s for s in sentences if not _is_ritual_sentence(s)]
        removed.extend(s.strip() for s in sentences if _is_ritual_sentence(s))
        if len(kept) == len(sentences):
            out.append(ln)
        elif kept:
            out.append(" ".join(kept))
    if head:
        return head[:-1] + _collapse_blank_runs(head[-1:] + out)
    return _collapse_blank_runs(out)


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


def _strip_tail_ritual(body: str) -> tuple[str, list[str]]:
    """본문 끝 구역의 사인오프·옛 슬로건·면책 문장을 벗기고 (본문, 뺀 문장 목록)을 돌려준다.

    끝 _TAIL_ZONE_LINES 줄을 문장 단위로 보고 의식 문장만 뺀다(본문 문장은 남김).
    뺀 만큼 구역이 위로 올라가므로, 더 뺄 것이 없을 때까지 되풀이한다(멱등 보장).
    """
    lines = body.rstrip().splitlines()
    removed: list[str] = []
    while True:
        stripped = _strip_ritual_in_zone(lines, removed)
        if stripped == lines:
            return "\n".join(lines).rstrip(), removed
        lines = stripped


def _strip_tail_ritual_lines(body: str) -> str:
    return _strip_tail_ritual(body)[0]


def removed_tail_ritual(text: str) -> list[str]:
    """ensure_closing이 꼬리 구역에서 지우는 문장 목록(관측·검수용). 앵커·penult 줄은 제외."""
    return _strip_tail_ritual(strip_closing_tail(text))[1]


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
