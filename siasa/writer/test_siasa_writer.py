"""siasa_writer 단위 테스트 — 프롬프트 구성·선택 로직(모델 비의존)."""
from siasa_writer import build_user_prompt, pick_best, OUTLINE, CLOSE, SYSTEM, SLEN_GUIDE
import script_guard as g

BODY = open(__file__.replace("test_siasa_writer.py", "fixture_good.txt"), encoding="utf-8").read()
BODY = BODY.split("나는 투자를 오래 해온 사람이지만")[0].strip()   # 옛 면책·클로징 앞 순수 본문


def test_close_matches_guard_closing():
    assert CLOSE == g.CLOSING


def test_prompt_contains_all_sections():
    p = build_user_prompt("환율 급등")
    for i in range(1, len(OUTLINE) + 1):
        assert f"{i})" in p
    assert "주제: 환율 급등" in p
    assert "사천오백자 이상" in p


def test_sentence_length_guide_in_system():
    # 스파이크 GO(avg_slen 43.8→35.5)로 검증된 문장길이 레버가 SYSTEM에 반영
    assert SLEN_GUIDE in SYSTEM
    assert "짧고 단정" in SLEN_GUIDE


def test_sentence_length_guide_in_user_prompt():
    # 검증된 treatment는 system+user 양쪽에 지침 주입 → user 프롬프트에도 반영
    assert SLEN_GUIDE in build_user_prompt("환율 급등")


def test_pick_best_prefers_publishable_longest():
    short = "짧다.\n" + g.CLOSING_RITUAL
    longp = BODY + "\n" + g.CLOSING_RITUAL          # 발행가능(길고 형식 OK)
    chosen, ok = pick_best([short, longp])
    assert ok is True
    assert chosen.count(CLOSE) == 1
    assert len(chosen) > len(short)


def test_pick_best_appends_closing_when_missing():
    chosen, _ = pick_best([BODY])  # 클로징 없는 본문
    assert CLOSE in chosen


# --- 이민수 프롬프트 v2a(2026-11-29 실측: 날조 0, 중반 이탈 54→30, 연결 비율 0.055→0.091) ---

def test_system_is_lee_minsu_without_legacy_narrator():
    assert "이민수 작가" in SYSTEM
    assert "임한수" not in SYSTEM


def test_system_scope_excludes_politics():
    assert "생활경제·사회현상" in SYSTEM
    assert "정치는 다루지 않습니다" in SYSTEM


def test_system_has_no_narrator_bio():
    # v1 실측: 화자 신상 문장이 "나는 오늘도…" 1인칭 일화·개인사 날조로 번졌다
    for bio in ("병원비", "교육비", "샌드위치", "직장인", "ENFJ"):
        assert bio not in SYSTEM


def test_system_forbids_fabricated_persona_and_sets_first_person():
    assert "사연이나 신상은 지어내지 않고" in SYSTEM
    assert "1인칭은 '저'를 씁니다" in SYSTEM


def test_system_drops_disclaimer_and_legacy_closing_instruction():
    # 면책은 영상 설명란으로 옮겼고, 클로징은 가드가 결정론으로 붙인다
    assert "면책 문구는 쓰지 않습니다" in SYSTEM
    assert "채널 멘트" not in SYSTEM


def test_outline_keeps_fifteen_slots_without_our_house():
    # 슬롯 수 = 분량 레버(15섹션 스캐폴딩). "우리 집"은 화자 개인사를 유도해서 뺐다
    assert len(OUTLINE) == 15
    assert "우리 집" not in "".join(OUTLINE)
    assert "시청자 가정" in "".join(OUTLINE)


def test_outline_follows_immersion_skeleton():
    joined = "".join(OUTLINE)
    for slot in ("생생한 생활 장면", "중심 질문", "이 영상만의 관점", "할 수 있는 일 세 가지", "비유로 닫는"):
        assert slot in joined
    assert "클로징" not in joined  # 클로징 문장은 모델이 아니라 가드 몫
