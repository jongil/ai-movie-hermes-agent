"""script_guard 단위 테스트 (AAA 패턴).

픽스처 fixture_good.txt = 임한수 시기 실제 발행 대본(옛 면책 + 옛 클로징).
현재 LoRA가 이 형태로 출력하므로 "LoRA 원출력형" 샘플로 그대로 쓴다.
"""
import os
import re

import pytest

from script_guard import (
    CLOSING, CLOSING_PENULT, CLOSING_RITUAL, LEGACY_CLOSING, LEGACY_PENULT,
    detect_degenerate, ensure_closing, finalize_script, format_violations,
    is_publishable, needs_retry, removed_tail_ritual, strip_closing_tail,
)

_FIX = os.path.join(os.path.dirname(__file__), "fixture_good.txt")
LEGACY = open(_FIX, encoding="utf-8").read().strip()          # LoRA 원출력형(옛 면책+옛 클로징)
_LEGACY_DISCLAIMER_START = "나는 투자를 오래 해온 사람이지만"
BODY = LEGACY.split(_LEGACY_DISCLAIMER_START)[0].strip()     # 면책·클로징 없는 순수 본문
GOOD = BODY + "\n\n" + CLOSING_RITUAL                          # 새 컨벤션 발행형


def test_closing_constants_are_lee_minsu_ritual():
    assert CLOSING == "복잡한 세상, 같이 제대로 읽어가요"
    assert CLOSING_PENULT == "저 이민수, 다음에도 우리 생활에 꼭 필요한 이야기 들고 찾아올게요."
    assert CLOSING_RITUAL == CLOSING_PENULT + "\n" + CLOSING + "."


# ---------- finalize_script ----------

def test_finalize_truncates_after_closing():
    text = GOOD + "\n```\n```\n구십팔째, 같은 문장. 구십구째, 같은 문장."
    out = finalize_script(text)
    assert out.endswith(CLOSING + ".")
    assert "```" not in out
    assert "구십팔째" not in out


def test_finalize_truncates_after_legacy_closing():
    # LoRA가 옛 클로징 뒤에 잡음을 이어 써도 옛 클로징에서 절단
    text = LEGACY + "\n잡음 꼬리입니다."
    out = finalize_script(text)
    assert out.endswith(LEGACY_CLOSING + ".")
    assert "잡음 꼬리" not in out


def test_finalize_keeps_period():
    assert finalize_script("본문.\n" + CLOSING + ".").endswith(CLOSING + ".")


def test_finalize_no_closing_returns_cleaned():
    out = finalize_script("본문 내용입니다.\n```\n```")
    assert "```" not in out
    assert "본문 내용입니다." in out


def test_finalize_strips_mojibake():
    out = finalize_script("흐름 속에 � 중요한 변화입니다.\n" + CLOSING + ".")
    assert "�" not in out


# ---------- detect_degenerate / format_violations ----------

def test_detect_degenerate_consecutive_lines():
    assert detect_degenerate("다른 줄.\n같은 줄.\n같은 줄.\n같은 줄.") is True


def test_detect_degenerate_window_repeat():
    assert detect_degenerate("경상수지적자가지속되고있습니다환율하락기대난" * 6) is True


def test_detect_non_degenerate():
    assert detect_degenerate("첫째 문장입니다. 둘째 문장은 다릅니다. 셋째 문장도 또 다릅니다.") is False


def test_format_violations_flags_arabic_and_fence():
    issues = format_violations("매출이 100억입니다.\n```\n")
    assert "arabic_digit" in issues
    assert "code_fence" in issues


def test_format_violations_clean():
    assert format_violations("매출이 백억입니다. 한글로만 씁니다.") == []


# ---------- is_publishable ----------

def test_is_publishable_good():
    assert is_publishable(GOOD) is True


def test_is_publishable_rejects_legacy_closing_by_default():
    # 옛 클로징만 있는 대본은 새 컨벤션 발행 불가
    assert is_publishable(LEGACY) is False


def test_is_publishable_rejects_mixed_legacy_remnant():
    # 새 의식이 있어도 옛 클로징이 남아 있으면 발행 불가
    assert is_publishable(BODY + "\n" + LEGACY_CLOSING + ".\n\n" + CLOSING_RITUAL) is False


def test_is_publishable_legacy_mode_for_corpus_tools():
    # 과거 코퍼스 도구(build_corpus_index·baseline_profile)는 옛 클로징 기준으로 판정
    assert is_publishable(LEGACY, closing=LEGACY_CLOSING) is True


def test_is_publishable_no_closing():
    assert is_publishable(BODY) is False


def test_is_publishable_too_short():
    assert is_publishable("짧은 글.\n" + CLOSING_RITUAL) is False


def test_is_publishable_degenerate_rejected():
    bad = BODY + "\n같은 줄.\n같은 줄.\n같은 줄.\n\n" + CLOSING_RITUAL
    assert is_publishable(bad) is False


# ---------- ensure_closing ----------

def test_ensure_closing_appends_when_missing():
    out = ensure_closing(BODY)
    assert out.endswith(CLOSING_RITUAL)
    assert out.count(CLOSING_PENULT) == 1


def test_ensure_closing_truncates_when_present():
    out = ensure_closing(BODY + "\n" + CLOSING_RITUAL + "\n```\n잡음")
    assert out.count(CLOSING) == 1
    assert out.endswith(CLOSING_RITUAL)
    assert "잡음" not in out


def test_ensure_closing_replaces_lora_legacy_output():
    # LoRA 원출력형: 옛 면책 3줄 + 옛 클로징 2줄 → 본문 보존 + 새 의식 1회, 옛 문구 0
    out = ensure_closing(LEGACY)
    assert out.startswith(BODY)
    assert out.endswith(CLOSING_RITUAL)
    assert out.count(CLOSING) == 1
    for old in (LEGACY_CLOSING, LEGACY_PENULT, "전문가는 아닙니다",
                "자료를 바탕으로 정리한 것일 뿐", "판단은 여러분이"):
        assert old not in out, old


def test_ensure_closing_keeps_body_disclaimer_far_from_closing():
    # 본문 중간의 신뢰도저하 문장은 지우지 않는다(quality_gate가 표면화)
    mid = "저는 전문가는 아닙니다.\n"
    text = mid + BODY + "\n\n" + LEGACY_PENULT + "\n" + LEGACY_CLOSING + "."
    out = ensure_closing(text)
    assert out.startswith(mid)


def test_ensure_closing_strips_paraphrased_signoff():
    text = BODY + "\n저는 다음에 또 유익한 이야기를 가지고 찾아뵙겠습니다.\n감사합니다."
    out = ensure_closing(text)
    assert "찾아뵙겠" not in out
    assert "감사합니다" not in out[-200:]
    assert out.endswith(CLOSING_RITUAL)


def test_ensure_closing_strips_new_style_paraphrase():
    text = BODY + "\n저도 다음에 또 좋은 이야기 들고 찾아올게요.\n같이 읽어가요."
    out = ensure_closing(text)
    assert out.count("찾아올게요") == 1
    assert out.endswith(CLOSING_RITUAL)


def test_ensure_closing_is_idempotent():
    once = ensure_closing(LEGACY)
    assert ensure_closing(once) == once


# ---------- needs_retry / strip_closing_tail ----------

def test_needs_retry_short_body():
    assert needs_retry("짧은 본문.\n" + CLOSING_RITUAL) is True


def test_needs_retry_short_body_legacy_closing():
    assert needs_retry("짧은 본문.\n" + LEGACY_PENULT + "\n" + LEGACY_CLOSING + ".") is True


def test_needs_retry_ok_when_long_body():
    assert needs_retry(GOOD) is False
    assert needs_retry(LEGACY) is False


def test_needs_retry_degenerate():
    assert needs_retry(BODY + "\n같은 줄.\n같은 줄.\n같은 줄.") is True


def test_strip_closing_tail_removes_ritual():
    out = strip_closing_tail(GOOD)
    assert CLOSING not in out
    assert CLOSING_PENULT not in out
    assert out == BODY


def test_strip_closing_tail_removes_legacy_ritual():
    out = strip_closing_tail(BODY + "\n\n" + LEGACY_PENULT + "\n" + LEGACY_CLOSING + ".")
    assert LEGACY_CLOSING not in out
    assert LEGACY_PENULT not in out
    assert out == BODY


def test_strip_closing_tail_no_closing_passthrough():
    text = "본문만 있습니다. 클로징 없음."
    assert strip_closing_tail(text) == text


def test_ensure_closing_keeps_body_sentence_on_disclaimer_line():
    # 같은 줄에 본문 문장 + 면책 문장 → 면책 문장만 빠지고 본문 문장은 남는다
    out = ensure_closing(BODY + "\n결론은 이겁니다. 저는 전문가는 아닙니다.\n\n" + LEGACY_CLOSING + ".")
    assert "결론은 이겁니다." in out
    assert "전문가는 아닙니다" not in out
    assert out.endswith(CLOSING_RITUAL)


def test_ensure_closing_keeps_body_sentence_on_signoff_line():
    out = ensure_closing(BODY + "\n이번 주에 꼭 확인해보세요. 감사합니다.")
    assert "이번 주에 꼭 확인해보세요." in out
    assert out.endswith(CLOSING_RITUAL)


# ---------- 실측 LoRA 꼬리 회귀 (2026-11-29 GPU 실측 3팔×6주제×2후보 = 36개) ----------
# 픽스처 = 각 후보 LoRA 원출력의 끝 10줄. 옛 슬로건 변형·사인오프 변형·면책 변형이 섞여 있다.
_TAILS_FIX = os.path.join(os.path.dirname(__file__), "fixture_lora_tails.txt")


def _load_real_tails():
    raw = open(_TAILS_FIX, encoding="utf-8").read()
    out = []
    for blk in raw.split("\n=====\n"):
        head, _, body = blk.strip().partition("\n")
        out.append((head.lstrip("# ").strip(), body))
    return out


REAL_TAILS = _load_real_tails()
# 최종본 꼬리에 남으면 안 되는 옛 의식 흔적(구현과 별개로 손으로 적은 목록).
# 본문의 "~챙겨갑시다" 같은 할아버지 어미는 의식이 아니다 → 가드가 아니라 validate가 표면화
_RESIDUE_RE = re.compile(
    r"복잡한 세상[, ][^.\n]*갑시다|찾아뵙겠|찾겠습니다|임한수|나 임|유익한 이야기|전문가[는가] 아닙|판단은 여러분"
    r"|최종 (?:판단|결정)은|참고용|정리한 것일? ?뿐|바탕으로 정리한|전달할 뿐"
)


def test_real_tail_fixture_has_all_candidates():
    assert len(REAL_TAILS) == 36


@pytest.mark.parametrize("label,tail", REAL_TAILS, ids=[t[0] for t in REAL_TAILS])
def test_real_lora_tail_leaves_single_ritual_and_no_residue(label, tail):
    out = ensure_closing(BODY + "\n\n" + tail)
    assert out.endswith(CLOSING_RITUAL)
    assert out.count(CLOSING) == 1
    assert out.count(CLOSING_PENULT) == 1
    assert out.startswith(BODY)  # 꼬리 정리가 본문까지 파먹지 않는다
    zone = out[len(BODY):-len(CLOSING_RITUAL)]
    assert not _RESIDUE_RE.search(zone), zone


@pytest.mark.parametrize("label,tail", REAL_TAILS, ids=[t[0] for t in REAL_TAILS])
def test_real_lora_tail_is_idempotent(label, tail):
    once = ensure_closing(BODY + "\n\n" + tail)
    assert ensure_closing(once) == once


def test_ensure_closing_strips_ritual_above_body_lines_in_tail_zone():
    # 면책이 꼬리 맨 끝이 아니라 본문 두 줄 위에 있어도 지우고, 본문 두 줄은 남긴다
    tail = ("저는 전문가는 아닙니다.\n"
            "오늘 한 이야기는 제가 찾은 자료들을 정리한 것일 뿐입니다.\n"
            "최종 판단은 여러분이 하셔야 합니다.\n"
            "다만 데이터를 바탕으로 차분하게 생각해 보시는 것은 권합니다.\n"
            "큰 그림을 보는 습관이 복잡한 세상에서 자신을 지키는 힘이 됩니다.")
    out = ensure_closing(BODY + "\n\n" + tail)
    assert "다만 데이터를 바탕으로 차분하게 생각해 보시는 것은 권합니다." in out
    assert "큰 그림을 보는 습관이 복잡한 세상에서 자신을 지키는 힘이 됩니다." in out
    assert "전문가는 아닙니다" not in out
    assert "정리한 것일 뿐" not in out
    assert "최종 판단은" not in out


def test_ensure_closing_strips_slogan_paraphrase():
    for slogan in ("복잡한 세상, 제대로 알고 살아갑시다.", "복잡한 세상 제대로 살아갑시다.",
                   "복잡한 세상, 제대로 알아가며 살아가자는 뜻입니다.",
                   "복잡한 세상, 그대로 살지 않겠다는 마음으로."):
        out = ensure_closing(BODY + "\n" + slogan)
        assert slogan not in out, slogan
        assert out.count("복잡한 세상") == BODY.count("복잡한 세상") + 1


def test_ensure_closing_keeps_body_line_starting_with_slogan_words():
    # "복잡한 세상이지만 …" 같은 본문 문장은 의식이 아니다
    line = "복잡한 세상이지만 제대로 알고 있으면 겁낼 일이 줄어듭니다."
    out = ensure_closing(BODY + "\n" + line)
    assert line in out


def test_ensure_closing_strips_signoff_name_variants():
    for signoff in ("나 임이 다음에 또 유익한 이야기 가지고 찾겠습니다.",
                    "나 임선호 다음에 또 유익한 이야기 가지고 찾아뵙겠습니다.",
                    "임한수였습니다."):
        out = ensure_closing(BODY + "\n" + signoff)
        assert signoff not in out, signoff


# ---------- 과삭제 방지: 의식 단어가 들어 있어도 정상 본문 문장은 남는다 (리뷰 재현 입력) ----------
BODY_SENTENCES_WITH_RITUAL_WORDS = [
    "이 표는 참고용으로 쓰기 좋습니다.",
    "최종 결정은 다음 금통위에서 나옵니다.",
    "임한수 의원은 법안을 발의했습니다.",
    "유익한 이야기 가지고 왔다는 말이 있지만 사실은 다릅니다.",
    "뉴스는 참고만 해도 됩니다.",
    "정부가 발표한 내용을 바탕으로 정리한 내용입니다.",
    "언론은 사실을 전달할 뿐입니다.",
    "판단은 여러분이 하시고, 우선 금리부터 보세요.",
    "오늘 한 이야기가 여러분의 판단에 도움이 되었으면 합니다.",
    "다음에 은행에 가시면 금리 인하 요구권부터 찾아보세요.",
    # 2차 리뷰 재현 입력
    "판단은 여러분 가계 형편에 맞게 하시는 게 좋습니다.",
    "복잡한 세상, 이 제도들을 차분한 마음으로 살펴보세요.",
    "저는 임대 수익이 아니라 안정이 중요하다고 봅니다.",
    "저는 임신 중인 분을 만났습니다.",
    "나는 임금이 오르길 바란다는 분도 많습니다.",
    "다음에 통장을 만들 때 금리를 찾겠습니다.",
]


@pytest.mark.parametrize("sentence", BODY_SENTENCES_WITH_RITUAL_WORDS)
def test_body_sentence_with_ritual_words_survives_in_tail_zone(sentence):
    text = BODY + "\n\n" + sentence + "\n그래서 대출 계획을 점검해보세요."
    out = ensure_closing(text)
    assert sentence in out
    assert removed_tail_ritual(text) == []


def test_body_sentence_survives_next_to_real_ritual():
    text = BODY + "\n최종 결정은 다음 금통위에서 나옵니다.\n판단은 여러분이 하시는 겁니다.\n" + LEGACY_PENULT
    out = ensure_closing(text)
    assert "최종 결정은 다음 금통위에서 나옵니다." in out
    assert "판단은 여러분이 하시는 겁니다." not in out
    # 맨 끝 옛 penult 줄은 앵커 단계(strip_closing_tail)에서 빠지고, 구역 제거 목록에는 면책만 남는다
    assert removed_tail_ritual(text) == ["판단은 여러분이 하시는 겁니다."]


def test_blank_lines_outside_tail_zone_untouched():
    para = "문단 하나입니다.\n\n\n\n문단 둘입니다."
    out = ensure_closing(para + "\n\n" + BODY)
    assert out.startswith(para)


def test_removed_tail_ritual_lists_real_tail_rituals():
    removed = removed_tail_ritual(BODY + "\n\n" + REAL_TAILS[0][1])
    assert removed == ["나는 임한수, 다음에 또 유익한 이야기 가지고 찾아뵙겠습니다."]


# 2차 리뷰 재현: 실측 밖 흔한 변형도 꼬리에서 지운다(옛 화자 이름이 TTS로 나가면 안 된다)
LEGACY_VARIANTS_TO_STRIP = [
    "다음 시간에 또 찾아뵙겠습니다.",
    "지금까지 임한수였습니다.",
    "저는 임한수입니다.",
    "다음에 또 뵙겠습니다.",
    "복잡한 세상일수록 제대로 알고 살아갑시다.",
    "같이 읽어가요.",
    "판단은 여러분이 하시는 거예요.",
    "결정은 여러분의 몫입니다.",
    "저는 전문가가 아니라서 정확하지 않을 수 있습니다.",
    "오늘도 끝까지 들어주셔서 감사합니다.",
]


@pytest.mark.parametrize("sentence", LEGACY_VARIANTS_TO_STRIP)
def test_legacy_variant_stripped_in_tail_zone(sentence):
    text = BODY + "\n이번 주에 고지서부터 확인해보세요.\n" + sentence
    out = ensure_closing(text)
    assert sentence not in out
    assert "이번 주에 고지서부터 확인해보세요." in out
    assert removed_tail_ritual(text) == [sentence]


# ---------- 새 이름 사인오프: LoRA가 옛 사인오프 틀에 "이민수"를 넣는다(11-29 라이브 1편) ----------
LIVE_TAIL_LINE = "나는 오늘도 내 자리에서 정보를 정리한다. 복잡한 세상, 제대로 읽어나가자. 나는 이민수였다."
LIVE_BODY_LINE = ("복잡하게 생각하실 필요 없습니다. 오늘 밤, 혹은 이번 주말에 딱 세 가지만 확인해 보세요. "
                  "이 세 가지만 알아도 다음 달 고지서가 두렵지 않게 됩니다.")


def test_live_new_name_signoff_line_stripped_body_kept():
    text = BODY + "\n\n" + LIVE_BODY_LINE + "\n\n" + LIVE_TAIL_LINE + "\n\n" + CLOSING_RITUAL
    out = ensure_closing(text)
    assert out == BODY + "\n\n" + LIVE_BODY_LINE + "\n\n" + CLOSING_RITUAL
    assert removed_tail_ritual(text) == [
        "나는 오늘도 내 자리에서 정보를 정리한다.",
        "복잡한 세상, 제대로 읽어나가자.",
        "나는 이민수였다.",
    ]


NEW_NAME_VARIANTS_TO_STRIP = [
    "나는 이민수였다.",
    "저는 이민수였습니다.",
    "지금까지 이민수였습니다.",
    "저는 이민수입니다.",
    "나 이민수, 다음에도 좋은 이야기 들고 올게.",
    "나는 오늘도 내 자리에서 정보를 정리한다.",
    "저는 오늘도 제 자리에서 자료를 정리합니다.",
    "복잡한 세상, 제대로 읽어나가자.",
    "복잡한 세상, 같이 제대로 읽어나가요.",
    "복잡한 세상, 함께 읽어가자.",
]


@pytest.mark.parametrize("sentence", NEW_NAME_VARIANTS_TO_STRIP)
def test_new_name_variant_stripped_in_tail_zone(sentence):
    text = BODY + "\n이번 주에 고지서부터 확인해보세요.\n" + sentence
    out = ensure_closing(text)
    assert sentence not in out
    assert "이번 주에 고지서부터 확인해보세요." in out
    assert removed_tail_ritual(text) == [sentence]


NEW_NAME_BODY_SENTENCES = [
    "저 이민수가 직접 고지서를 계산해봤습니다.",
    "이민수 씨네 집은 관리비가 두 배가 됐습니다.",
    "저는 오늘도 아이 교육비를 챙깁니다.",
    "복잡한 세상, 우리 집 고지서부터 같이 읽어보세요.",
    "나는 내 자리에서 할 일을 하겠다는 분이 많습니다.",
    # 리뷰 재현: 이름·직분·슬로건 모양이지만 본문인 문장
    "저 이민수, 솔직히 놀랐습니다.",
    "저 이민수, 지난달 보험료를 보고 놀랐습니다.",
    "나는 이민수, 서른여덟 살 직장인이다.",
    "그 사람이 바로 이민수였다.",
    "나는 오늘도 내 자리에서 출근하는 사람들을 본다.",
    "저는 오늘도 내 자리에서 고지서를 열어봅니다.",
    "복잡한 세상, 이제 우리도 앞으로 나아가자.",
    "복잡한 세상, 월급이 오르기 전에 함께 챙기러 가자.",
]


@pytest.mark.parametrize("sentence", NEW_NAME_BODY_SENTENCES)
def test_new_name_body_sentence_survives_in_tail_zone(sentence):
    text = BODY + "\n\n" + sentence + "\n그래서 대출 계획을 점검해보세요."
    out = ensure_closing(text)
    assert sentence in out
    assert removed_tail_ritual(text) == []
