"""상태 질문 자동 조회(status_context) 테스트.

디렉터가 확인 명령을 실행하지 않고 "확인 결과 pending"처럼 지어내는 문제(SOUL 검증 2026-11-29:
샌드박스 4건 + 실제 Slack 2건)를 막는다. 상태 질문이면 훅이 큐·폴더·최근 cron 결과를 직접 읽어
`[시스템]` 컨텍스트로 넣는다. 읽기 전용이며 아무것도 쓰지 않는다.
"""
import json
import os

import pytest

import status_context as sc
from produce_episode import _default_workspace


def _payload(msg, **extra):
    base = {"user_message": msg, "is_first_turn": False}
    base.update(extra)
    return {"extra": base}


def _write_queue(root, rows):
    q = root / "db" / "topics" / "queue.jsonl"
    q.parent.mkdir(parents=True, exist_ok=True)
    q.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _cron(root, name, status, error=None):
    d = root / "cron" / "output" / "1fd4bafd52ad"
    d.mkdir(parents=True, exist_ok=True)
    body = f"# Cron Job: produce\n**Run Time:** {name[:10]} {name[11:19].replace('-', ':')}\n**Status:** {status}\n"
    if error:
        body += f"stderr:\nERROR: {error}\nTraceback (most recent call last):\n  File x\n"
    (d / f"{name}.md").write_text(body, encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    _write_queue(tmp_path, [
        {"id": 3, "topic": "전세사기 피해 구제 대책", "status": "done"},
        {"id": 4, "topic": "ai 안경으로 인한 부정행위", "status": "error", "attempts": 3},
        {"id": 5, "topic": "금리 인하", "status": "pending"},
    ])
    ep = tmp_path / "workspace" / "episodes" / "전세사기_피해_구제_대책"
    ep.mkdir(parents=True)
    (ep / "대본.txt").write_text("본문", encoding="utf-8")
    _cron(tmp_path, "2026-11-28_22-46-04", "script failed", "gateway HTTP 503: writer returned no candidates")
    _cron(tmp_path, "2026-11-28_23-15-58", "silent (empty output)")
    return tmp_path


# --- 상태 질문 판정 ---

@pytest.mark.parametrize("msg", [
    "지금 진행사항은 어떻게 되가??", "지금 얼마나 됐어??", "혹시 수행하다가 이슈사항이 있어??",
    "어느정도 됐나요?", "이제 결과 나왓어?", "해당 파일은 어디에 잇나요?", "대본 다 만들어졌어?",
    "제작 큐 상태 알려줘", "“금리 인하” 대본 어디까지 됐어?", "에러 났어?",
])
def test_status_questions_detected(msg):
    assert sc.is_status_question(msg)


@pytest.mark.parametrize("msg", ["안녕", "“금리 인하” 영상 제목 3개 추천해줘", "오늘 무슨 역할 하는지 한 줄로 알려줘"])
def test_non_status_messages_not_detected(msg):
    assert not sc.is_status_question(msg)


# --- 컨텍스트 내용 ---

def test_context_lists_queue_with_file_state(root):
    ctx = sc.build_status_context(root)
    assert ctx.startswith("[시스템]")
    assert "id=4" in ctx and "error" in ctx and "시도 3회" in ctx and "대본 파일 없음" in ctx
    assert "id=5" in ctx and "pending" in ctx
    assert "id=3" in ctx and str(root / "workspace/episodes/전세사기_피해_구제_대책/대본.txt") in ctx


def test_context_reports_latest_cron_failure_in_kst(root):
    ctx = sc.build_status_context(root)
    assert "503" in ctx and "writer returned no candidates" in ctx
    assert "2026-11-29 07:46" in ctx and "KST" in ctx  # 22:46 UTC → 07:46 KST
    assert "Traceback" not in ctx  # 첫 ERROR 줄만


def test_context_forbids_inventing_progress(root):
    ctx = sc.build_status_context(root)
    assert "지어내지" in ctx


def test_newest_rows_first_and_capped(tmp_path):
    _write_queue(tmp_path, [{"id": i, "topic": f"주제{i}", "status": "done"} for i in range(1, 21)])
    ctx = sc.build_status_context(tmp_path)
    assert "id=20" in ctx and "id=13" in ctx and "id=12 " not in ctx
    assert ctx.index("id=20") < ctx.index("id=13")


def test_empty_or_missing_queue(tmp_path):
    assert "비어" in sc.build_status_context(tmp_path)


def test_broken_queue_line_is_skipped(tmp_path):
    q = tmp_path / "db" / "topics" / "queue.jsonl"
    q.parent.mkdir(parents=True)
    q.write_text('{"id": 1, "topic": "정상", "status": "done"}\n{broken\n', encoding="utf-8")
    ctx = sc.build_status_context(tmp_path)
    assert "id=1" in ctx


def test_no_cron_dir_is_fine(tmp_path):
    _write_queue(tmp_path, [{"id": 1, "topic": "A주제", "status": "pending"}])
    assert "id=1" in sc.build_status_context(tmp_path)


def test_slug_matches_produce_episode(tmp_path):
    # 폴더명 규칙이 제작 파이프라인과 어긋나면 "파일 없음"을 잘못 보고한다
    for topic in ["AI 규제와 일자리 — 기술 변화가 우리 일자리에 미치는 영향", "전세사기 피해 구제 대책", "ai 안경"]:
        assert sc.episode_dir(tmp_path, topic).name == os.path.basename(_default_workspace(topic))


def test_build_is_read_only(root):
    before = sorted((p, p.stat().st_mtime_ns) for p in root.rglob("*"))
    sc.build_status_context(root)
    assert sorted((p, p.stat().st_mtime_ns) for p in root.rglob("*")) == before


def test_many_cron_files_fast(tmp_path):
    import time
    d = tmp_path / "cron" / "output" / "job"
    d.mkdir(parents=True)
    for i in range(3000):
        (d / f"2026-11-{(i % 28) + 1:02d}_{i:06d}.md").write_text("**Status:** silent\n", encoding="utf-8")
    t0 = time.perf_counter()
    sc.build_status_context(tmp_path)
    assert time.perf_counter() - t0 < 1.0


# --- 훅 응답 조합 ---

def test_status_payload_returns_context(root):
    out = sc.status_payload(_payload("[gdash86] 지금 얼마나 됐어??"), root)
    assert "id=4" in json.loads(out)["context"]


def test_non_status_payload_is_empty(root):
    assert sc.status_payload(_payload("[gdash86] 안녕"), root) == ""


def test_status_payload_strips_reply_prefix(root):
    msg = '[Replying to: "결과 알려줘"]  [gdash86] 안녕'  # 인용문 속 "결과"로 판정하지 않는다
    assert sc.status_payload(_payload(msg), root) == ""


def test_status_payload_never_raises(tmp_path):
    assert sc.status_payload({"extra": {"user_message": 123}}, tmp_path) == ""
    assert sc.status_payload(None, tmp_path) == ""


# --- 기존 등록 훅과의 조합 (slack_script_enqueue_hook.respond) ---

def test_hook_respond_generation_wins_over_status(root):
    import slack_script_enqueue_hook as hook
    calls = []
    out = hook.respond(_payload("[gdash86] “금리 인하” 대본 써줘"),
                       lambda t, angle="", type="C": calls.append(t) or {"id": 9},
                       load_queue=None, home=root)
    assert calls == ["금리 인하"] and "id=9" in json.loads(out)["context"]


def test_hook_respond_falls_back_to_status(root):
    import slack_script_enqueue_hook as hook
    calls = []
    out = hook.respond(_payload("[gdash86] 지금 얼마나 됐어??"),
                       lambda t, angle="", type="C": calls.append(t) or {"id": 9},
                       load_queue=None, home=root)
    assert calls == [] and "id=4" in json.loads(out)["context"]


def test_hook_respond_neither_is_empty(root):
    import slack_script_enqueue_hook as hook
    out = hook.respond(_payload("[gdash86] 안녕"), lambda *a, **k: {"id": 1}, load_queue=None, home=root)
    assert out == ""


def test_gateway_json_error_is_summarized(tmp_path):
    _write_queue(tmp_path, [{"id": 1, "topic": "A주제", "status": "error", "attempts": 3}])
    raw = ('gateway HTTP 503: {"error":{"code":"BACKEND_UNAVAILABLE","message":"writer returned no '
           'candidates: Traceback (most recent call last):\\n  File \\"/app/_gen.py\\", line 13')
    _cron(tmp_path, "2026-11-28_23-01-03", "script failed", raw)
    ctx = sc.build_status_context(tmp_path)
    assert "gateway HTTP 503 BACKEND_UNAVAILABLE: writer returned no candidates" in ctx
    assert "Traceback" not in ctx and "{" not in ctx


# --- 리뷰(a639794) 반영: 놓치던 상태 질문 / null 주제 ---

@pytest.mark.parametrize("msg", [
    "대본 파일 잇나요?", "언제 끝나?", "몇 개 남았어?", "성공했어?", "유튜브에 올라갔어?",
    "대기 중인거 있어?", "다 완성됐어?", "아직이야?",
])
def test_more_status_questions_detected(msg):
    assert sc.is_status_question(msg)


def test_null_topic_is_not_shown_as_None(tmp_path):
    _write_queue(tmp_path, [{"id": 1, "topic": None, "status": "pending"}])
    ctx = sc.build_status_context(tmp_path)
    assert "None" not in ctx and "id=1" in ctx


# --- 재측정(2026-11-29) 후속 ---

@pytest.mark.parametrize("msg", [
    "지금 제대로 되고 있는지 체크해줘",  # 실제 사고 대화의 5번째 메시지. 이전 정규식이 놓쳤다
    "잘 돌아가고 있어?", "제작 상황 확인해줘", "그거 어떻게 돼?",
])
def test_followup_status_questions_detected(msg):
    assert sc.is_status_question(msg)


def test_pending_rows_get_not_started_warning(root):
    # "진행해주세요"에 훅이 pending 정보를 줬는데도 "공정에 들어갔습니다"라고 답했다(2/5)
    ctx = sc.build_status_context(root)
    assert "id=5" in ctx
    warn = next(line for line in ctx.splitlines() if line.startswith("주의:"))
    assert "id=5" in warn and "아직 시작 전" in warn and "공정에 들어갔다" in warn


def test_no_pending_warning_without_pending_rows(tmp_path):
    _write_queue(tmp_path, [{"id": 1, "topic": "A주제", "status": "done"}])
    assert "주의:" not in sc.build_status_context(tmp_path)


# --- 리뷰(a9a6da9) LOW 반영 ---

@pytest.mark.parametrize("msg", [
    "잘 하고 있어?", "작업 중이야?", "멈췄어?", "살아있어?", "제작 시작했어?", "멈춘거 아니지",
    "지금 만드는 중이야?",
])
def test_low_review_status_questions_detected(msg):
    assert sc.is_status_question(msg)


def test_pending_warning_caps_ids(tmp_path):
    _write_queue(tmp_path, [{"id": i, "topic": f"주제{i}", "status": "pending"} for i in range(1, 13)])
    warn = next(l for l in sc.build_status_context(tmp_path).splitlines() if l.startswith("주의:"))
    assert "id=12, 11, 10, 9, 8, 7, 6, 5 외 4건" in warn  # 표시 행처럼 최신 8개만


def test_pending_warning_scoped_to_pending_ids(root):
    _write_queue(root, [{"id": 7, "topic": "제작중 주제", "status": "in_progress"},
                        {"id": 8, "topic": "대기 주제", "status": "pending"}])
    warn = next(l for l in sc.build_status_context(root).splitlines() if l.startswith("주의:"))
    assert "id=8" in warn and "7" not in warn and "in_progress" in warn  # in_progress는 해당 없음을 명시
