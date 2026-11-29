"""validate 단위 테스트 — 새 지침(이민수) 형식 검사 + 몰입 진단."""
import subprocess
import sys
from pathlib import Path

from validate import validate

PENULT = "저 이민수, 다음에도 우리 생활에 꼭 필요한 이야기 들고 찾아올게요."
LAST = "복잡한 세상, 같이 제대로 읽어가요."

# 타입 C(40자 이내) 통과용 문단 — 연결 문장·짧은 문장·정보 문장 혼합
_PARA = (
    "요즘 손주 봐주시는 부모님들 많으시죠?\n"
    "황혼 육아라는 말이 흔해졌습니다.\n"
    "그런데요.\n"
    "이건 집안 사정만은 아닙니다.\n"
    "우리 사회 구조가 만든 변화이기도 하죠.\n"
    "맞벌이 가구가 꾸준히 늘었습니다.\n"
    "아이 맡길 곳은 그만큼 늘지 않았습니다.\n"
    "그 빈자리를 할머니 할아버지가 채웁니다.\n"
    "혹시 우리 집도 그렇지 않으신가요?\n"
    "지자체 돌봄수당부터 한번 확인해보세요."
)


def _script(n_paras: int = 25, tail: str = "") -> str:
    body = "\n\n".join([_PARA] * n_paras)
    return body + tail + "\n\n" + PENULT + "\n" + LAST


def _has(errors: list[str], word: str) -> bool:
    return any(word in e for e in errors)


def test_passing_script_has_no_errors():
    r = validate(_script(), "C")
    assert 4000 <= r["metrics"]["chars"] <= 6000
    assert r["errors"] == []
    assert r["ok"] is True


def test_closing_mismatch_is_error():
    text = _script().replace(LAST, "복잡한 세상, 제대로 읽어갑시다.")
    r = validate(text, "C")
    assert _has(r["errors"], "클로징")
    assert r["ok"] is False


def test_in_script_disclaimer_is_error():
    tail = "\n\n오늘 이야기는 공개된 자료를 바탕으로 흐름을 정리한 것임을 밝혀둡니다."
    r = validate(_script(tail=tail), "C")
    assert _has(r["errors"], "면책")


def test_grandpa_speech_is_error():
    tail = "\n\n제가 보니 그렇더군요."
    r = validate(_script(tail=tail), "C")
    assert _has(r["errors"], "할아버지 말투")


def test_first_person_na_is_error():
    tail = "\n\n나는 그렇게 생각합니다."
    r = validate(_script(tail=tail), "C")
    assert _has(r["errors"], "나는/내가")


def test_politics_word_is_error():
    tail = "\n\n이번 총선 이후 달라진 점입니다."
    r = validate(_script(tail=tail), "C")
    assert _has(r["errors"], "정치")


def test_format_violations_detected():
    tail = "\n\n물가가 3퍼센트 올랐습니다 (통계청)."
    r = validate(_script(tail=tail), "C")
    assert _has(r["errors"], "아라비아 숫자")
    assert _has(r["errors"], "괄호")


def test_sentence_length_limit_by_type():
    long_line = "\n\n" + "가" * 30 + "입니다."
    assert not _has(validate(_script(tail=long_line), "C")["errors"], "자 초과")
    assert _has(validate(_script(tail=long_line), "A")["errors"], "25자 초과")


def test_length_out_of_range_is_error():
    r = validate(_script(n_paras=3), "C")
    assert _has(r["errors"], "분량")


def test_mid_section_dropout_paragraph_is_error():
    # 15~65% 지점에 연결 문장 없는 사실 나열 문단 → 이탈 위험
    flat = "\n".join(["통계청 자료에 따르면 가구 수가 늘었습니다."] * 6)
    paras = [_PARA] * 25
    paras.insert(8, flat)
    text = "\n\n".join(paras) + "\n\n" + PENULT + "\n" + LAST
    r = validate(text, "C")
    assert _has(r["errors"], "이탈 위험")


def test_too_few_short_sentences_is_error():
    text = _script().replace("그런데요.\n", "그런데 이 부분은 조금 더 살펴볼 필요가 있습니다.\n")
    r = validate(text, "C")
    assert _has(r["errors"], "짧은 끊는 문장")


def test_required_terms_missing_is_error():
    r = validate(_script(), "C", ["조부모 돌봄수당", "황혼 육아"])
    assert _has(r["errors"], "조부모 돌봄수당")
    assert not _has(r["errors"], "'황혼 육아'")


def test_too_many_todos_is_error():
    tail = "\n\n첫째 확인.\n둘째 신청.\n셋째 비교.\n넷째 점검."
    r = validate(_script(tail=tail), "C")
    assert _has(r["errors"], "할 일")


def test_questions_are_listed_for_manual_recall_check():
    r = validate(_script(), "C")
    assert "요즘 손주 봐주시는 부모님들 많으시죠?" in r["questions"]


def test_too_short_text_does_not_crash():
    r = validate("한 줄", "C")
    assert r["ok"] is False


def test_cli_exit_code(tmp_path: Path):
    good = tmp_path / "good.txt"
    good.write_text(_script(), encoding="utf-8")
    bad = tmp_path / "bad.txt"
    bad.write_text(_script(n_paras=3), encoding="utf-8")
    script = Path(__file__).with_name("validate.py")
    ok = subprocess.run([sys.executable, str(script), str(good), "C"], capture_output=True, text=True)
    ng = subprocess.run([sys.executable, str(script), str(bad), "C"], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout
    assert ng.returncode == 1
    assert "통과" in ok.stdout and "실패" in ng.stdout


# ---------- 문단형 출력: LoRA는 한 줄에 여러 문장을 쓴다(11-29 라이브 1편) ----------
def _paragraph_form(text: str) -> str:
    """빈 줄로 나뉜 문단 안의 줄바꿈을 공백으로 합친다(클로징 2줄은 그대로)."""
    body, _, closing = text.rpartition("\n\n" + PENULT)
    paras = [" ".join(p.split("\n")) for p in body.split("\n\n")]
    return "\n\n".join(paras) + "\n\n" + PENULT + closing


def test_paragraph_form_has_same_metrics_as_line_form():
    line_form = _script()
    para_form = _paragraph_form(line_form)
    assert para_form.count("\n") < line_form.count("\n")  # 정말 문단형인지
    a, b = validate(line_form, "C"), validate(para_form, "C")
    assert b["errors"] == a["errors"] == []
    assert b["metrics"]["connect_ratio"] == a["metrics"]["connect_ratio"]
    assert b["metrics"]["short_sentences"] == a["metrics"]["short_sentences"]
    assert [row["n"] for row in b["paragraphs"]] == [row["n"] for row in a["paragraphs"]]


def test_paragraph_form_sentence_limit_counts_sentences_not_lines():
    # 짧은 문장 여러 개가 한 줄에 있어도 문장 길이 초과로 잡지 않는다
    r = validate(_paragraph_form(_script()), "C")
    assert not _has(r["errors"], "자 초과")
    assert not _has(r["errors"], "연속")
