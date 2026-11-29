"""다이제스트 테스트: 슬랙 메시지 형식·이스케이프·발송·기록·실패 알림·동시 실행 (가짜 의존성)."""
import fcntl
import json
import subprocess

import pytest

import news_digest as nd

NOW = "2026-11-28T23:07:00+00:00"          # KST 11월 29일(일) 오전 8:07


def issue(cid, title, outlets=("연합뉴스", "경향신문")):
    return {"cluster_id": cid, "title": title, "titles": [title], "outlets": sorted(outlets),
            "latest": NOW, "sources": [{"name": o, "url": f"https://{i}.e/{cid}", "title": title, "snippet": "s"}
                                       for i, o in enumerate(sorted(outlets))]}


SUMMARY = {"lines": ["적립금이 202조원 줄었다."], "why": "노후 자금과 연결된다."}


def test_format_message_header_items_links_and_footer():
    msg = nd.format_message([
        {"issue": issue("c1", "국민연금 202조 감소"), "summary": SUMMARY, "reason": ""},
        {"issue": issue("c2", "동국제강 사장 승진"), "summary": None, "reason": "원문에 없는 숫자: 30억"},
    ], NOW)
    assert msg.splitlines()[0] == "*시사 뉴스 다이제스트* · 11월 29일(일) 오전 8:07"
    assert "*1. 국민연금 202조 감소*  · 보도 2곳" in msg
    assert "• 적립금이 202조원 줄었다." in msg
    assert "> 왜 중요한가: 노후 자금과 연결된다." in msg
    assert "<https://0.e/c1|경향신문> · <https://1.e/c1|연합뉴스>" in msg
    assert "*2. 동국제강 사장 승진*" in msg and "_요약 생략: 원문에 없는 숫자: 30억_" in msg
    assert "대본 써줘" in msg.splitlines()[-1]


def test_format_message_escapes_slack_control_characters():
    msg = nd.format_message([{"issue": issue("c1", "A&B <속보> 금리"), "summary": None, "reason": "x"}], NOW)
    assert "A&amp;B &lt;속보&gt; 금리" in msg


def test_format_message_evening_label():
    assert "오후 5:07" in nd.format_message([], "2026-11-29T08:07:00+00:00").splitlines()[0]


class Deps:
    """run_digest에 넣는 가짜 의존성 묶음."""

    def __init__(self, tmp_path, issues, send_ok=True, collect_error=None):
        self.paths = nd.Paths(
            store=tmp_path / "articles.jsonl", sources=tmp_path / "sources.json",
            digests=tmp_path / "digests.jsonl", corpus=tmp_path / "index.jsonl",
            queue=tmp_path / "queue.jsonl", writer_env=tmp_path / ".env",
            lock=tmp_path / ".digest.lock")
        (tmp_path / ".env").write_text("ASB_GATEWAY_URL=http://gw:8000\nASB_API_KEY=k\n", encoding="utf-8")
        self.issues, self.send_ok, self.collect_error = issues, send_ok, collect_error
        self.sent = []

    def collect(self, store, sources, now):
        if self.collect_error:
            raise self.collect_error
        return {"added": 0, "total": 0, "clusters": 0, "errors": {}}

    def select(self, paths, now):
        return self.issues

    def summarize(self, issues, cfg, queue_path):
        return [{"cluster_id": i["cluster_id"], "summary": SUMMARY, "reason": ""} for i in issues]

    def send(self, text):
        self.sent.append(text)
        if self.send_ok == "timeout":
            raise subprocess.TimeoutExpired("hermes", 60)
        if not self.send_ok:
            raise RuntimeError("hermes send exit 1")


def run(deps, **kw):
    return nd.run_digest(deps.paths, NOW, collect=deps.collect, select=deps.select,
                         summarize=deps.summarize, send=deps.send, **kw)


def test_run_digest_sends_and_records_only_after_success(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")])
    res = run(deps)
    assert res["sent"] is True and len(deps.sent) == 1
    rows = [json.loads(x) for x in deps.paths.digests.read_text(encoding="utf-8").splitlines()]
    assert [r["status"] for r in rows] == ["pending", "sent"]
    assert rows[0]["sent_at"] == NOW and rows[0]["items"][0]["cluster_id"] == "c1"
    assert rows[0]["items"][0]["sources"][0]["url"].startswith("https://")


def _rows(deps):
    return [json.loads(x) for x in deps.paths.digests.read_text(encoding="utf-8").splitlines()]


def test_run_digest_known_send_failure_marks_failed_so_issue_can_retry(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")], send_ok=False)
    res = run(deps)
    assert res["sent"] is False and "hermes send" in res["error"]
    assert [r["status"] for r in _rows(deps)] == ["pending", "failed"]
    import news_select
    assert news_select.recent_sent_cluster_ids(deps.paths.digests, NOW) == set()


def test_run_digest_send_timeout_keeps_pending_to_avoid_duplicate_post(tmp_path):
    # 타임아웃이면 게시됐을 수도 있다 → pending 유지 → 다음 회차에서 같은 사건을 다시 올리지 않는다.
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")], send_ok="timeout")
    res = run(deps)
    assert res["sent"] is False and "불확실" in res["error"]
    assert [r["status"] for r in _rows(deps)] == ["pending"]
    import news_select
    assert news_select.recent_sent_cluster_ids(deps.paths.digests, NOW) == {"c1"}


def test_run_digest_does_not_post_when_pending_record_cannot_be_written(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")])
    deps.paths.digests.mkdir()                 # 파일 자리에 디렉터리 → 기록 실패
    res = run(deps)
    assert res["sent"] is False and deps.sent[:-1] == []      # 본 게시 없음(실패 알림만)
    assert deps.sent[-1].startswith("[뉴스 다이제스트 실패]")


def test_run_digest_failure_posts_short_notice(tmp_path):
    deps = Deps(tmp_path, [], collect_error=OSError("disk"))
    res = run(deps)
    assert res["sent"] is False
    assert len(deps.sent) == 1 and deps.sent[0].startswith("[뉴스 다이제스트 실패]")
    assert "OSError" in deps.sent[0]


def test_run_digest_no_issues_sends_nothing(tmp_path):
    deps = Deps(tmp_path, [])
    res = run(deps)
    assert res == {"sent": False, "reason": "기준을 넘는 새 이슈 없음", "collect": deps.collect(None, None, None)}
    assert deps.sent == []


def test_run_digest_dry_run_returns_message_without_sending(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")])
    res = run(deps, dry_run=True)
    assert res["sent"] is False and res["message"].startswith("*시사 뉴스 다이제스트*")
    assert deps.sent == [] and not deps.paths.digests.exists()


def test_run_digest_skips_when_locked(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "x")])
    with open(deps.paths.lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run(deps) == {"sent": False, "reason": "다른 다이제스트가 실행 중"}
    assert deps.sent == []


def test_hermes_send_builds_command_and_raises_on_failure():
    calls = []

    class R:
        def __init__(self, code):
            self.returncode, self.stderr = code, "boom"

    def runner(cmd, input, text, capture_output, timeout):
        calls.append((cmd, input))
        return R(0 if len(calls) == 1 else 1)

    nd.hermes_send("안녕", runner=runner)
    cmd, body = calls[0]
    assert cmd[:4] == [nd.HERMES_BIN, "-p", "trend-researcher", "send"]
    assert ["--to", nd.SLACK_TARGET] == cmd[4:6] and body == "안녕"
    with pytest.raises(RuntimeError):
        nd.hermes_send("x", runner=runner)


def test_format_message_neutralizes_media_tag():
    msg = nd.format_message([{"issue": issue("c1", "MEDIA:/etc/passwd 첨부"), "summary": None, "reason": "x"}], NOW)
    assert "MEDIA:" not in msg


@pytest.mark.parametrize("title", ["Media:/tmp/x.png 첨부", "media:~/a.pdf", "mEDIA:C:\\a.txt", "[[as_document]] 속보", "[[audio_as_voice]]"])
def test_format_message_neutralizes_hermes_directives_case_insensitive(title):
    import re
    msg = nd.format_message([{"issue": issue("c1", title), "summary": None, "reason": "x"}], NOW)
    assert not re.search(r"(?i)media:", msg) and "[[" not in msg
