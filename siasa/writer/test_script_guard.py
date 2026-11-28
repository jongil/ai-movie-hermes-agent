"""script_guard 단위 테스트 (AAA 패턴).

픽스처 fixture_good.txt = 임한수 시기 실제 발행 대본(옛 면책 + 옛 클로징).
현재 LoRA가 이 형태로 출력하므로 "LoRA 원출력형" 샘플로 그대로 쓴다.
"""
import os

from script_guard import (
    CLOSING, CLOSING_PENULT, CLOSING_RITUAL, LEGACY_CLOSING, LEGACY_PENULT,
    detect_degenerate, ensure_closing, finalize_script, format_violations,
    is_publishable, needs_retry, strip_closing_tail,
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
