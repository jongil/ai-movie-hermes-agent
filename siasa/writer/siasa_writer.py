"""시사베테랑 작가 — e6 LoRA + 아웃라인 스캐폴딩 + 가드(best-of-N).

분량 레버 = 구체 소제목 아웃라인(naive ~2.3K → ~3.3-3.5K). 이어쓰기/재작성은
LoRA의 완결 아크 학습 때문에 ~2.5K 천장에 막혀 채택 안 함.
형식·클로징은 가드(ensure_closing)가 결정론 보장.
"""
from __future__ import annotations
import re

CLOSE = "복잡한 세상, 같이 제대로 읽어가요"  # = script_guard.CLOSING (2026-11-29 이민수 의식)
# 문장길이 레버 — 스파이크 GO(avg_slen 43.8→35.5, −19%, 부수피해0)로 검증.
# system+user 양쪽 주입이 검증된 형태(plans/20260616-1757-writer-prompt-lever-spike.md).
SLEN_GUIDE = (
    "문장은 짧고 단정하게 끊어 쓰세요. 한 문장은 한 호흡(약 마흔 자 이내)에 읽히도록 하고, "
    "긴 문장은 두세 문장으로 나누세요."
)
# 이민수 프롬프트 v2a — 2026-11-29 GPU 실측(plans/20261129-0822-siasa-writer-concept-lee-minsu.md):
# 날조 0, 중반 이탈 문단 54→30, 연결 비율 0.055→0.091, 클로징 12/12.
# 화자 신상(직장인·교육비·병원비)은 넣지 않는다. v1에서 LoRA가 "나는 오늘도…" 일화와 개인사 날조로 옮겼다.
# LoRA의 1인칭 "내가" 습관은 프롬프트로 다 못 막는다. validate가 오류로 표면화한다(REVIEW).
SYSTEM = (
    "당신은 시사 베테랑 채널의 이민수 작가입니다. 주어진 주제로 5070 시니어 대상 "
    "생활경제·사회현상 유튜브 내레이션 대본을 작성합니다. 정치는 다루지 않습니다. "
    "정보는 '~입니다', 공감은 '~거든요', '~죠'로 씁니다. 사실 기반 분석, 생생한 장면으로 여는 도입, "
    "쉬운 말 변환, 한글 숫자 표기를 지키고, 면책 문구는 쓰지 않습니다. "
    "화자 자신의 사연이나 신상은 지어내지 않고, 장면은 시청자 가정을 예로 듭니다. "
    "1인칭은 '저'를 씁니다. " + SLEN_GUIDE
)
# 몰입 뼈대(도입 장면 → 중심 질문 → 관점 → 할 일 세 덩어리 → 비유로 닫기)를 15섹션으로 명시해
# 단일패스 분량도 확보한다. 클로징 두 줄은 가드(ensure_closing)가 붙인다.
OUTLINE = [
    "가장 생생한 생활 장면으로 여는 도입(시청자 가정을 예로, '~했다고 해볼게요')",
    "그 장면이 현실이 된 이유와 핵심 숫자 하나",
    "시청자가 품을 중심 질문 하나 던지기",
    "질문에 대한 답의 첫 번째 조각과 '그럼 여러분 집은?'에 답하는 한 줄",
    "답의 두 번째 조각과 시청자 가정에 주는 의미",
    "답의 세 번째 조각과 시청자 가정에 주는 의미",
    "비슷한 과거 사례나 해외 비교",
    "여기까지 정리하며 시청자에게 건네는 확인 질문",
    "다른 뉴스에서 듣기 어려운 이 영상만의 관점 하나",
    "도입 장면 속 그 가정으로 돌아가 생기는 변화",
    "시청자 가정의 가계와 일상에 미치는 영향",
    "지금 판단할 때 기준이 되는 한 가지",
    "지금 할 수 있는 일 세 가지",
    "세 가지 할 일을 영상 처음의 비유로 묶어 정리",
    "그 비유로 닫는 짧은 마무리",
]
GEN_CONFIG = dict(repetition_penalty=1.3, no_repeat_ngram_size=8, temperature=0.7, top_p=0.9)
EOS_ID = 106  # gemma4 <turn|>


def build_user_prompt(topic: str, min_chars: int = 4500) -> str:
    """아웃라인 스캐폴딩 user 프롬프트 — 채울 섹션을 명시해 분량 유도."""
    flow = "\n".join(f"{i+1}) {s}" for i, s in enumerate(OUTLINE))
    return (
        f"주제: {topic}\n\n"
        f"이 주제로 시사베테랑 대본을 작성하되, 아래 흐름을 모두 충분히 길고 깊게 풀어 "
        f"전체 본문이 {_kor_num(min_chars)} 이상이 되게 작성해 주세요. "
        "각 단락마다 구체적 수치(한글로), 사례, 일상 비유를 넣고 절대 요약하지 마세요.\n" + flow + "\n"
        + SLEN_GUIDE + "\n"
    )


def _kor_num(n: int) -> str:
    return {3000: "삼천자", 3500: "삼천오백자", 4000: "사천자", 4500: "사천오백자", 5000: "오천자"}.get(n, f"{n}자")


def pick_best(candidates: list[str]):
    """가드 적용 후 best 선택: 발행가능 중 최장, 없으면 비퇴화 최장.

    siasa_writer는 script_guard에 의존하지만 순환참조 방지 위해 지연 import.
    """
    from script_guard import ensure_closing, is_publishable, detect_degenerate
    finals = [ensure_closing(c) for c in candidates]
    pub = [t for t in finals if is_publishable(t)]
    if pub:
        return max(pub, key=len), True
    nondeg = [t for t in finals if not detect_degenerate(t)] or finals
    return max(nondeg, key=len), False
