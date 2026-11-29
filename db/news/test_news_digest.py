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


def test_format_message_header_items_links_and_footer():
    msg = nd.format_message([{"issue": issue("c1", "국민연금 202조 감소")}, {"issue": issue("c2", "동국제강 사장 승진")}], NOW)
    assert msg.splitlines()[0] == "*시사 뉴스 다이제스트* · 11월 29일(일) 오전 8:07"
    assert "*1. 국민연금 202조 감소*  · 보도 2곳" in msg
    assert "<https://0.e/c1|경향신문> · <https://1.e/c1|연합뉴스>" in msg
    assert "*2. 동국제강 사장 승진*" in msg
    assert "요약" not in msg.replace("요약해", "")      # LLM 요약 없음
    assert "대본 써줘" in msg.splitlines()[-1]


def test_format_message_escapes_slack_control_characters():
    msg = nd.format_message([{"issue": issue("c1", "A&B <속보> 금리")}], NOW)
    assert "A&amp;B &lt;속보&gt; 금리" in msg


def test_format_message_evening_label():
    assert "오후 5:07" in nd.format_message([], "2026-11-29T08:07:00+00:00").splitlines()[0]


class Deps:
    """run_digest에 넣는 가짜 의존성 묶음."""

    def __init__(self, tmp_path, issues, send_ok=True, collect_error=None):
        self.paths = nd.Paths(
            store=tmp_path / "articles.jsonl", sources=tmp_path / "sources.json",
            digests=tmp_path / "digests.jsonl", corpus=tmp_path / "index.jsonl",
            queue=tmp_path / "queue.jsonl", lock=tmp_path / ".digest.lock")
        self.issues, self.send_ok, self.collect_error = issues, send_ok, collect_error
        self.sent = []

    def collect(self, store, sources, now):
        if self.collect_error:
            raise self.collect_error
        return {"added": 0, "total": 0, "clusters": 0, "errors": {}}

    def select(self, paths, now):
        return self.issues

    def send(self, text):
        self.sent.append(text)
        if self.send_ok == "timeout":
            raise subprocess.TimeoutExpired("hermes", 60)
        if not self.send_ok:
            raise RuntimeError("hermes send exit 1")


def run(deps, **kw):
    return nd.run_digest(deps.paths, NOW, collect=deps.collect, select=deps.select, send=deps.send, **kw)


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
    msg = nd.format_message([{"issue": issue("c1", "MEDIA:/etc/passwd 첨부")}], NOW)
    assert "MEDIA:" not in msg


@pytest.mark.parametrize("title", ["Media:/tmp/x.png 첨부", "media:~/a.pdf", "mEDIA:C:\\a.txt", "[[as_document]] 속보", "[[audio_as_voice]]"])
def test_format_message_neutralizes_hermes_directives_case_insensitive(title):
    import re
    msg = nd.format_message([{"issue": issue("c1", title)}], NOW)
    assert not re.search(r"(?i)media:", msg) and "[[" not in msg


def test_digest_record_has_no_summary_field(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")])
    run(deps)
    row = json.loads(deps.paths.digests.read_text(encoding="utf-8").splitlines()[0])
    assert "summary" not in row["items"][0]


# ---- 5차 리뷰 반영 ----

def _with_sources(deps, n=9):
    deps.paths.sources.write_text(json.dumps([{"id": f"s{i}"} for i in range(n)]), encoding="utf-8")


@pytest.mark.parametrize("collected,notice", [
    ({"errors": {f"s{i}": "URLError: down" for i in range(9)}}, "수집 실패 9/9곳"),
    ({"errors": {f"s{i}": "URLError: down" for i in range(5)}}, "수집 실패 5/9곳"),
    ({"skipped": "다른 수집이 실행 중"}, "수집 건너뜀"),
])
def test_run_digest_alerts_when_collection_mostly_fails(tmp_path, collected, notice):
    deps = Deps(tmp_path, [])                               # 기존 저장분엔 새 이슈 없음 → 예전엔 조용히 끝났다
    _with_sources(deps)
    deps.collect = lambda store, sources, now: collected
    res = run(deps)
    assert res["sent"] is False and notice in res["error"]
    assert len(deps.sent) == 1 and deps.sent[0].startswith("[뉴스 다이제스트 실패]") and notice in deps.sent[0]


def test_run_digest_tolerates_minor_source_failures(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "국민연금 202조 감소")])
    _with_sources(deps)
    deps.collect = lambda store, sources, now: {"added": 3, "errors": {"s0": "stale"}}
    res = run(deps)
    assert res["sent"] is True and res["collect"]["errors"] == {"s0": "stale"}


@pytest.mark.parametrize("text", ["[[[as_document]] 속보", "[[[[audio_as_voice]]", "x[[[[[as_document]]"])
def test_neutralize_directives_handles_nested_brackets(text):
    out = nd.neutralize_directives(text)
    assert "[[" not in out


def test_failure_notice_is_neutralized(tmp_path):
    deps = Deps(tmp_path, [], collect_error=OSError("MEDIA:/tmp/x.png [[as_document]]"))
    run(deps)
    assert "MEDIA:" not in deps.sent[0] and "[[" not in deps.sent[0]


# ---- 후속(6차 리뷰 LOW) ----

def test_link_encodes_whitespace_and_angle_brackets_in_url():
    out = nd._link({"url": "https://a/b c\n>d<e|f\tg", "name": "A|<B>"})
    assert out == "<https://a/b%20c%0A%3Ed%3Ce%7Cf%09g|A|&lt;B&gt;>"
    assert "\n" not in out and " " not in out.split("|")[0]
