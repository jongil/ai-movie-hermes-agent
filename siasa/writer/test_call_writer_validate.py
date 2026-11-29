"""call_writer의 validate 진단 첨부 테스트 — .review.txt에 표면화만(차단 아님)."""
import importlib.util
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_CW = _HERE.parents[1] / "profiles" / "writer" / "skills" / "siasa-writer" / "call_writer.py"
_spec = importlib.util.spec_from_file_location("call_writer", _CW)
cw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cw)

RITUAL = ("저 이민수, 다음에도 우리 생활에 꼭 필요한 이야기 들고 찾아올게요.\n"
          "복잡한 세상, 같이 제대로 읽어가요.")


def test_default_validate_path_points_to_writer_module():
    assert Path(cw.VALIDATE_PATH).resolve() == (_HERE / "validate.py").resolve()


def test_format_validate_reports_failures_without_raising():
    out = cw.format_validate("짧은 본문입니다.\n\n" + RITUAL, "C")
    assert "몰입·형식 진단" in out
    assert "type=C" in out
    assert "=== 실패 ===" in out
    assert "분량" in out


def test_format_validate_missing_module_is_soft(tmp_path):
    out = cw.format_validate("본문", "C", validate_path=str(tmp_path / "none.py"))
    assert "실행 불가" in out


def test_parse_args_type_default_and_choice():
    assert cw.parse_args(["주제"]).type == "C"
    assert cw.parse_args(["주제", "out.txt", "--type", "A"]).type == "A"
