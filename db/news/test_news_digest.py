"""다이제스트 테스트: 분야별 슬랙 메시지·인기 수치·이스케이프·발송·기록·보관·실패 알림·동시 실행 (가짜 의존성)."""
import fcntl
import json
import subprocess

import pytest

import news_digest as nd

NOW = "2026-11-28T23:07:00+00:00"          # KST 11월 29일(일) 오전 8:07
DOMAINS = {"연합뉴스": "www.yna.co.kr", "경향신문": "www.khan.co.kr", "한겨레": "www.hani.co.kr"}


def issue(cid, title, outlets=("연합뉴스", "경향신문")):
    return {"cluster_id": cid, "title": title, "titles": [title], "outlets": sorted(outlets),
            "latest": NOW, "sources": [{"name": o, "url": f"https://{DOMAINS.get(o, 'www.yna.co.kr')}/{cid}",
                                        "title": title, "snippet": "s"} for o in sorted(outlets)]}


def one(*issues, field="경제"):
    return {field: list(issues)}


def test_format_message_header_items_links_and_footer():
    msg = nd.format_message(one(issue("c1", "국민연금 202조 감소"), issue("c2", "동국제강 사장 승진")), NOW)
    assert msg.splitlines()[0] == "**시사 뉴스 다이제스트** · 11월 29일(일) 오전 8:07"
    assert "**1. 국민연금 202조 감소**  · 보도 2곳" in msg
    assert "<https://www.khan.co.kr/c1|경향신문> · <https://www.yna.co.kr/c1|연합뉴스>" in msg
    assert "**2. 동국제강 사장 승진**" in msg
    assert "요약" not in msg.replace("요약해", "")      # LLM 요약 없음
    assert "대본 써줘" in msg.splitlines()[-1]


def test_format_message_escapes_slack_control_characters():
    msg = nd.format_message(one(issue("c1", "A&B <속보> 금리 <!channel> <@U123>")), NOW)
    assert "A&amp;B &lt;속보&gt; 금리 &lt;!channel&gt; &lt;＠U123&gt;" in msg


def test_format_message_evening_label():
    assert "오후 5:07" in nd.format_message({}, "2026-11-29T08:07:00+00:00").splitlines()[0]


class Deps:
    """run_digest에 넣는 가짜 의존성 묶음. issues는 리스트(경제 분야) 또는 {분야: [이슈]}."""

    def __init__(self, tmp_path, issues, send_ok=True, collect_error=None):
        self.paths = nd.Paths(
            store=tmp_path / "articles.jsonl", sources=tmp_path / "sources.json",
            digests=tmp_path / "digests.jsonl", corpus=tmp_path / "index.jsonl",
            queue=tmp_path / "queue.jsonl", lock=tmp_path / ".digest.lock",
            usage=tmp_path / "usage.json", archive=tmp_path / "archive")
        self.issues = issues if isinstance(issues, dict) else ({"경제": issues} if issues else {})
        self.send_ok, self.collect_error = send_ok, collect_error
        self.sent, self.archived, self.signal_calls = [], [], []
        self.signal_data = {"ranking": {}, "youtube": {}}

    def collect(self, store, sources, now):
        if self.collect_error:
            raise self.collect_error
        return {"added": 0, "total": 0, "clusters": 0, "errors": {}}

    def select(self, paths, now):
        return self.issues

    def signals(self, paths, issues, now):
        self.signal_calls.append([i["cluster_id"] for i in issues])
        return self.signal_data

    def archive(self, paths, picked, digest_id, now):
        self.archived.append((picked, digest_id))
        return {"added": sum(len(v) for v in picked.values())}

    def send(self, text):
        self.sent.append(text)
        if self.send_ok == "timeout":
            raise subprocess.TimeoutExpired("hermes", 60)
        if not self.send_ok:
            raise RuntimeError("hermes send exit 1")


def run(deps, **kw):
    return nd.run_digest(deps.paths, NOW, collect=deps.collect, select=deps.select, send=deps.send,
                         signals=deps.signals, archive=deps.archive, **kw)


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
    assert res["sent"] is False and res["message"].startswith("**시사 뉴스 다이제스트**")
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
    msg = nd.format_message(one(issue("c1", "MEDIA:/etc/passwd 첨부")), NOW)
    assert "MEDIA:" not in msg


@pytest.mark.parametrize("title", ["Media:/tmp/x.png 첨부", "media:~/a.pdf", "mEDIA:C:\\a.txt", "[[as_document]] 속보", "[[audio_as_voice]]"])
def test_format_message_neutralizes_hermes_directives_case_insensitive(title):
    import re
    msg = nd.format_message(one(issue("c1", title)), NOW)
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


# ---- Phase 4B: 분야별·인기 수치·보관 ----

def test_message_has_every_field_section_in_order_and_empty_note():
    msg = nd.format_message({"노후": [issue("c2", "기초연금 인상")], "경제": [issue("c1", "코스피 급등")]}, NOW)
    heads = [ln for ln in msg.splitlines() if ln.startswith("**【")]
    assert heads == ["**【경제】**", "**【부동산】**", "**【정책】**", "**【노후】**", "**【AI·일자리】**"]
    assert msg.count("새 사건 없음") == 3
    assert msg.index("코스피 급등") < msg.index("기초연금 인상")


def test_header_states_selection_rules_including_aging_exception():
    header = nd.format_message({}, NOW).splitlines()[1]
    assert "24시간" in header and "2곳 이상" in header and "노후" in header and "48시간" in header and "1곳" in header


def test_popularity_numbers_shown_without_video_titles():
    it = {**issue("c1", "코스피 급등"), "popularity": {"score": 0.6, "hankyung_rank": 3, "youtube": {
        "views": 12345, "comments": 67, "videos": [{"title": "<!channel> 영상 제목", "channel": "YTN"}]}}}
    msg = nd.format_message(one(it), NOW)
    assert "인기: 유튜브 조회 12,345 · 댓글 67 · 한경 많이 본 3위" in msg
    assert "영상 제목" not in msg and "YTN" not in msg


def test_no_popularity_line_without_signals():
    it = {**issue("c1", "코스피 급등"), "popularity": {"score": 0.1, "hankyung_rank": None, "youtube": None}}
    assert "인기:" not in nd.format_message(one(it), NOW)


def test_disallowed_source_links_are_dropped():
    it = issue("c1", "코스피 급등")
    it["sources"].append({"name": "가짜", "url": "https://evil.example/x"})
    msg = nd.format_message(one(it), NOW)
    assert "evil.example" not in msg and "가짜" not in msg
    bad = {**issue("c2", "x"), "sources": [{"name": "가짜", "url": "javascript:alert(1)"}]}
    assert "출처: 링크 없음" in nd.format_message(one(bad), NOW)


def test_long_title_is_capped():
    msg = nd.format_message(one(issue("c1", "가" * 1000)), NOW)
    assert "가" * nd.TITLE_MAX_CHARS + "…" in msg and "가" * (nd.TITLE_MAX_CHARS + 1) not in msg


def test_pipeline_reranks_by_popularity_and_keeps_top_n(tmp_path):
    issues = [issue(f"c{k}", f"사건 {k}") for k in range(8)]
    deps = Deps(tmp_path, {"경제": issues})
    deps.signal_data = {"ranking": {"c7": 1}, "youtube": {}}
    res = run(deps, dry_run=True)
    msg = res["message"]
    assert msg.index("사건 7") < msg.index("사건 0") and "사건 5" not in msg
    assert deps.signal_calls == [[f"c{k}" for k in range(8)]]
    assert res["signals"] == {"ranking": 1, "youtube": 0}


def test_dry_run_never_archives_or_records(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "코스피 급등")])
    run(deps, dry_run=True)
    assert deps.archived == [] and not deps.paths.digests.exists() and deps.sent == []


def test_archive_runs_after_successful_send_with_same_digest_id(tmp_path):
    deps = Deps(tmp_path, {"경제": [issue("c1", "코스피 급등")], "노후": [issue("c2", "기초연금 인상")]})
    res = run(deps)
    assert res["sent"] is True and res["archive"] == {"added": 2}
    (picked, digest_id), = deps.archived
    assert digest_id == _rows(deps)[0]["digest_id"] and [i["cluster_id"] for i in picked["노후"]] == ["c2"]


def test_archive_failure_does_not_change_sent_status_or_alert(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "코스피 급등")])
    deps.archive = lambda *a: (_ for _ in ()).throw(RuntimeError("disk"))
    res = run(deps)
    assert res["sent"] is True and res["archive"]["error"] == "RuntimeError"
    assert [r["status"] for r in _rows(deps)] == ["pending", "sent"] and len(deps.sent) == 1


def test_no_archive_when_send_fails_or_times_out(tmp_path):
    for mode in (False, "timeout"):
        deps = Deps(tmp_path / str(mode), [issue("c1", "코스피 급등")], send_ok=mode)
        deps.paths.digests.parent.mkdir(parents=True, exist_ok=True)
        run(deps)
        assert deps.archived == []


def test_signal_failure_falls_back_to_selection_order(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "첫째"), issue("c2", "둘째")])
    deps.signals = lambda *a: (_ for _ in ()).throw(RuntimeError("quota"))
    res = run(deps)
    assert res["sent"] is True and deps.sent[0].index("첫째") < deps.sent[0].index("둘째")


def test_digest_record_items_are_flat_with_field_and_popularity(tmp_path):
    it = {**issue("c2", "기초연금 인상")}
    deps = Deps(tmp_path, {"경제": [issue("c1", "코스피 급등")], "노후": [it]})
    deps.signal_data = {"ranking": {}, "youtube": {"c2": {"views": 10, "comments": 2, "videos": [{"title": "t"}]}}}
    run(deps)
    items = _rows(deps)[0]["items"]
    assert [(i["no"], i["field"], i["cluster_id"]) for i in items] == [(1, "경제", "c1"), (2, "노후", "c2")]
    assert items[1]["popularity"] == {"score": pytest.approx(items[1]["popularity"]["score"]), "hankyung_rank": None,
                                      "youtube_views": 10, "youtube_comments": 2}
    import news_select
    assert news_select.recent_sent_cluster_ids(deps.paths.digests, NOW) == {"c1", "c2"}


def test_oversized_message_fails_instead_of_truncating(tmp_path, monkeypatch):
    monkeypatch.setattr(nd, "SLACK_MAX_CHARS", 100)
    deps = Deps(tmp_path, [issue("c1", "코스피 급등")])
    res = run(deps)
    assert res["sent"] is False and "길이" in res["error"] and not deps.paths.digests.exists()


def test_default_paths_include_usage_and_archive():
    p = nd.default_paths()
    assert p.usage.name == "youtube_usage.json" and p.archive.name == "archive"


def test_items_in_a_field_are_separated_by_blank_line():
    lines = nd.format_message(one(issue("c1", "첫째"), issue("c2", "둘째")), NOW).splitlines()
    second = next(k for k, ln in enumerate(lines) if ln.startswith("**2. "))
    assert lines[second - 1] == "" and lines[second - 2].startswith("출처:")


# ---- 4B 리뷰 반영 ----

def test_title_cannot_carry_links_mentions_or_break_bold():
    title = "속보 [로그인](https://evil.example/x) www.evil.example/y naver.com @channel *굵게* _기울_ ~취소~ `코드`"
    msg = nd.format_message(one(issue("c1", title)), NOW)
    line = next(ln for ln in msg.splitlines() if ln.startswith("**1. "))
    inner = line[len("**1. "):line.rindex("**  · 보도")]
    assert not any(ch in inner for ch in "[]()*_~`@")
    assert "://" not in inner and "www." not in inner and "evil.example" not in inner and "naver.com" not in inner
    assert "속보" in inner and "로그인" in inner


def test_title_strips_invisible_and_bidi_chars():
    msg = nd.format_message(one(issue("c1", "코스​피‮ 급등")), NOW)
    assert "**1. 코스피 급등**" in msg


def test_title_keeps_korean_brackets_readable():
    msg = nd.format_message(one(issue("c1", "[속보] 코스피 3.5% 급등(종합)")), NOW)
    assert "**1. ［속보］ 코스피 3.5% 급등（종합）**" in msg


def test_failure_notice_is_slack_escaped(tmp_path):
    deps = Deps(tmp_path, [], collect_error=OSError("<!channel> <https://evil.example|클릭>"))
    run(deps)
    assert "<!channel>" not in deps.sent[0] and "<https://evil" not in deps.sent[0]


def test_link_brackets_are_percent_encoded():
    out = nd._link({"url": "https://www.yna.co.kr/a[[b]]", "name": "연합"})
    assert "[" not in out.split("|")[0] and "%5B%5B" in out


def test_bad_signal_shapes_do_not_break_digest(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "코스피 급등")])
    deps.signal_data = {"ranking": None, "youtube": None}
    assert run(deps)["sent"] is True


def test_infinite_number_is_not_shown():
    it = {**issue("c1", "x"), "popularity": {"youtube": {"views": float("inf"), "comments": 1}, "hankyung_rank": None}}
    assert "유튜브 조회" not in nd.format_message(one(it), NOW)


def test_unknown_field_keys_are_ignored_everywhere(tmp_path):
    deps = Deps(tmp_path, {"경제": [issue("c1", "코스피 급등")], "연예": [issue("c9", "엉뚱")]})
    res = run(deps)
    (picked, _), = deps.archived
    assert res["items"] == 1 and {k for k, v in picked.items() if v} == {"경제"} and "연예" not in picked
    assert "엉뚱" not in deps.sent[0]


def test_archive_error_keeps_only_exception_type(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "코스피 급등")])
    deps.archive = lambda *a: (_ for _ in ()).throw(RuntimeError("https://evil.example 외부 텍스트"))
    assert run(deps)["archive"]["error"] == "RuntimeError"


# ---- 4B 후속 (재검증 리뷰 지적) ----

@pytest.mark.parametrize("bad", [
    {"ranking": {"c1": "3"}, "youtube": {}},
    {"ranking": {}, "youtube": {"c1": [1]}},
    {"ranking": {"c1": 10 ** 400}, "youtube": {}},
    {"ranking": {"c1": float("nan")}, "youtube": {}},
    {"ranking": {"c1": -1, "c2": True}, "youtube": {"c1": {"views": float("nan"), "comments": "x"}}},
])
def test_odd_signal_values_fall_back_to_selection_order(tmp_path, bad):
    deps = Deps(tmp_path, [issue("c1", "첫째"), issue("c2", "둘째")])
    deps.signal_data = bad
    res = run(deps, dry_run=True)
    assert res["dry_run"] is True and res["message"].index("첫째") < res["message"].index("둘째")


def test_failure_notice_cannot_form_markdown_link(tmp_path):
    deps = Deps(tmp_path, [], collect_error=ValueError("[클릭](http://evil.com/x) 끝"))
    run(deps)
    notice = deps.sent[0]
    assert "](" not in notice and "://" not in notice and "evil.com" not in notice


def test_domain_dot_after_hangul_or_fullwidth_is_neutralized():
    out = nd._title({"title": "삼성전자.com 한경.kr/x ｅｖｉｌ.com 3.5% U.S. 기준"})
    assert ".com" not in out and ".kr" not in out and "3.5%" in out and "U.S." in out


def test_link_url_encodes_markdown_chars():
    out = nd._link({"url": "https://www.yna.co.kr/a`b*c~d", "name": "연합"})
    assert not any(ch in out.split("|")[0] for ch in "`*~")


def test_digest_record_title_scrubbed_and_sources_allowlisted(tmp_path):
    it = issue("c1", "코스‮피\U000e0049 급등")
    it["sources"].append({"name": "가짜", "url": "https://evil.example/x"})
    deps = Deps(tmp_path, [it])
    run(deps)
    item = _rows(deps)[0]["items"][0]
    assert item["title"] == "코스피 급등"
    assert all("evil" not in s["url"] for s in item["sources"]) and len(item["sources"]) == 2


# ---- 후속 보안 리뷰(HIGH) ----

@pytest.mark.parametrize("text", ["삼성http://1.2.3.4/x", "9http://a/b", "_http://a", "기사http://intranet/x",
                                  "aaaaaaaaaaaaaaaaaaaaaa://x/y", "HTTPS://EVIL/x"])
def test_scheme_separator_neutralized_even_after_word_chars(text):
    assert "://" not in nd._plain(text)


def test_error_in_result_json_is_plain(tmp_path):
    deps = Deps(tmp_path, [], collect_error=ValueError("[클릭](http://evil.com/x)"))
    res = run(deps)
    assert "](" not in res["error"] and "://" not in res["error"]


def test_archive_error_string_from_archive_is_plain(tmp_path):
    deps = Deps(tmp_path, [issue("c1", "코스피 급등")])
    deps.archive = lambda *a: {"error": "[x](http://evil.com/y)", "added": 0}
    res = run(deps)
    assert "://" not in res["archive"]["error"] and "](" not in res["archive"]["error"]


def test_huge_view_counts_are_capped():
    data = nd._clean_signals({"youtube": {"c": {"views": 10 ** 5000, "comments": 10 ** 5000}}})
    assert data["youtube"]["c"]["views"] <= 10 ** 12 and data["youtube"]["c"]["comments"] <= 10 ** 12
