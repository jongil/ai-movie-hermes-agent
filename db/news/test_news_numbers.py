"""요약 숫자 게이트 테스트: 한글 단위 혼용 정규화 + 근거 없는 숫자 검출."""
from decimal import Decimal

import pytest

from news_numbers import extract_values, unsupported_numbers


@pytest.mark.parametrize("text,value", [
    ("202조원", 202 * 10**12),
    ("1만 5천 권", 15_000),
    ("1만5000권", 15_000),
    ("15,000권", 15_000),
    ("11.3만명", 113_000),
    ("11만 3천여 명", 113_000),
    ("코스피 4,900선", 4_900),
    ("4.3% 상승", Decimal("4.3")),
    ("3분기", 3),
])
def test_extract_values_normalizes_korean_units(text, value):
    assert value in extract_values(text)


def test_extract_values_keeps_separate_numbers_apart():
    assert extract_values("코스피 4% 코스닥 8%") == {4, 8}


def test_extract_values_does_not_join_numbers_across_words():
    # '5천' 앞에 '만' 단위가 없으면 이어 붙이지 않는다.
    assert extract_values("2026년 5천 명") == {2026, 5000}


def test_unsupported_numbers_empty_when_all_numbers_come_from_source():
    src = "국민연금 적립금이 석 달 만에 202조원 줄었다. 3분기 수익률 13%."
    summ = "국민연금 적립금이 3분기에 202조 원 감소했고 수익률은 13%였다."
    assert unsupported_numbers(summ, src) == []


def test_unsupported_numbers_reports_fabricated_number():
    src = "인터넷우체국 개인정보 11만 3천여 명 유출"
    summ = "약 11만 명의 개인정보가 유출됐고 피해액은 30억 원이다."
    assert unsupported_numbers(summ, src) == ["11만", "30억"]


def test_unsupported_numbers_accepts_equivalent_notation():
    assert unsupported_numbers("책 1만 5천 권", "15,000권 판매") == []


# ---- 리뷰 반영: 겹친 단위(천만·천억·백만) + Decimal 정확 비교 ----

@pytest.mark.parametrize("text,value", [
    ("3천억원", 3 * 10**11), ("5천만", 5 * 10**7), ("1백만원", 10**6), ("1억 2천만", 120_000_000),
    ("15조 3천억원", 15_300_000_000_000), ("9.7억", 970_000_000), ("2억 3000만", 230_000_000),
])
def test_extract_values_compound_units(text, value):
    assert Decimal(value) in extract_values(text)


@pytest.mark.parametrize("summary,source", [
    ("피해액 3천억원", "피해액 3천만원"), ("매출 5천억", "매출 5천만"), ("적자 2천억원", "적자 2000원"),
])
def test_unsupported_numbers_catches_scale_changes(summary, source):
    assert unsupported_numbers(summary, source) != []


@pytest.mark.parametrize("summary,source", [
    ("1억 2천만", "1억 2000만"), ("15조 3천억원", "15조 3000억원"), ("3천만원", "3000만원"),
    ("100만원", "1백만원"), ("9.7억", "9억 7000만"), ("2.3억", "2억 3000만"),
])
def test_unsupported_numbers_accepts_equivalent_compound_notation(summary, source):
    assert unsupported_numbers(summary, source) == []


# ---- 2차 리뷰 반영: 2단 구조(천·백·십 묶음 × 만·억·조) + 해석 불가 표기는 보수적으로 거부 ----

@pytest.mark.parametrize("text,value", [
    ("1천5백만원", 15_000_000), ("2천3백억원", 230_000_000_000), ("3천500만원", 35_000_000),
    ("1천 5백만", 15_000_000), ("1조 7백억", 1_070_000_000_000), ("1억 2천5백만", 125_000_000),
])
def test_extract_values_two_level_korean_numbers(text, value):
    assert Decimal(value) in extract_values(text)


def test_extract_values_does_not_split_two_level_number_into_parts():
    assert extract_values("지원금 1천5백만원") == {Decimal(15_000_000)}


@pytest.mark.parametrize("summary,source", [
    ("5백만원", "지원금 1천5백만원"), ("3백억", "매출 2천3백억원"), ("3천", "3천5백만원"),
    ("7백억", "1조 7백억"), ("500만원", "3천500만원"),
])
def test_unsupported_numbers_catches_partial_of_two_level_number(summary, source):
    assert unsupported_numbers(summary, source) != []


@pytest.mark.parametrize("summary,source", [
    ("1500만", "1천5백만원"), ("2천3백억", "2300억"), ("3천500만원", "3천5백만원"), ("1.07조", "1조 7백억"),
])
def test_unsupported_numbers_accepts_two_level_equivalents(summary, source):
    assert unsupported_numbers(summary, source) == []


@pytest.mark.parametrize("summary,source", [
    ("오백만원", "삼천오백만원"),          # 한글 수사는 값 계산 대신 원문에 같은 묶음이 그대로 있어야 한다
    ("수천억 원", "3천억 원"),
    ("천만 관객", "3천만 관객"),            # 숫자 뒤 '천만'은 독립 수사가 아니다
    ("3천오백만원", "3천만원"),             # 숫자+한글 수사 혼용은 해석 불가 → 거부
    ("5만3억", "5만3억"),                   # 붙어 있는데 단위가 커지는 표기는 해석 불가 → 거부
])
def test_unsupported_numbers_rejects_unverifiable_notation(summary, source):
    assert unsupported_numbers(summary, source) != []


@pytest.mark.parametrize("summary,source", [
    ("삼천오백만원", "피해액 삼천오백만원"), ("수십만 명", "수십만 명이 몰렸다"), ("이천시", "이천시 화재"),
    ("3일 오후", "3일 오후 발표"), ("석 달 만에", "석 달 만에 202조"), ("백화점", "백화점 매출"),
])
def test_unsupported_numbers_accepts_verbatim_hangul_and_ordinary_words(summary, source):
    assert unsupported_numbers(summary, source) == []


# ---- 3차 리뷰 반영: 한글 수사 deny-by-default + 공백 합침 제한 ----

@pytest.mark.parametrize("summary,source", [
    ("오만 명 사망", "5천 명 사망"), ("일억 달러", "천만 달러"), ("천 억", "1억"), ("삼 천", "3천"),
    ("삼억 원", "3억 원"),                    # 같은 값이어도 한글 수사는 원문에 같은 글자가 있어야 한다
    ("천 오백 명", "천 명이 왔고 오백 명이 떠났다"),   # 따로 있던 두 수사를 한 숫자로 합친 날조
    ("열 명", "다섯 명이 다쳤다"), ("스무 곳", "열 곳"),   # 고유어 수사 + 단위
])
def test_unsupported_numbers_rejects_unverified_hangul_numerals(summary, source):
    assert unsupported_numbers(summary, source) != []


@pytest.mark.parametrize("summary,source", [
    ("오만 명", "오만 명이 모였다"), ("천억", "천 억 원"), ("다섯 명", "다섯 명이 다쳤다"),
    ("조 장관", "조 장관이 밝혔다"), ("석 달 만에", "석 달 만에 202조"),
])
def test_unsupported_numbers_accepts_hangul_present_verbatim(summary, source):
    assert unsupported_numbers(summary, source) == []


@pytest.mark.parametrize("text,values", [
    ("5천 3건", {5000, 3}), ("1만 4.3%", {10_000, Decimal("4.3")}), ("1만 3% 증가", {10_000, 3}),
    ("1만 5000명", {15_000}), ("11만 3천여 명", {113_000}),
])
def test_whitespace_join_only_for_real_continuations(text, values):
    assert extract_values(text) == {Decimal(v) for v in values}


@pytest.mark.parametrize("text", ["조개류 6천300㎏", "천장서 침대가", "백사장에서", "서해 앞바다", "세대가 바뀐다", "열대 숲", "조사를 벌였다", "만들었다",
                                  "조명이 어우러진", "가수 조권 등", "천장에서", "조개를 판매",
                                  "조만간 발표", "조만간"])
def test_ordinary_words_are_not_hangul_numerals(text):
    from news_numbers import _hangul_numerals
    assert _hangul_numerals(text) == []


def test_day_count_before_man_is_not_unparseable():
    assert unsupported_numbers("24일만에 재개", "출항 24일만에 재개") == []
    assert unsupported_numbers("3일이백", "3일") != []


def test_single_unit_spaced_is_still_checked():
    from news_numbers import _hangul_numerals
    assert _hangul_numerals("천 명이 모였다") == ["천"] and _hangul_numerals("조 단위 순매수") == ["조"]
