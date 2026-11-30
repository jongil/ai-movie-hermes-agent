"""본문 보관 테스트: 추출(일반·조선 JSON) → 수집(robots·폴백) → 날짜별 JSONL/MD (네트워크 없음)."""
import json

import news_archive as na

NOW_MORNING = "2026-11-29T23:10:00+00:00"     # KST 11-30 08:10 → 아침
NOW_EVENING = "2026-11-30T08:10:00+00:00"     # KST 11-30 17:10 → 저녁
PARA = "증권시장안정펀드 가동 기대감과 인공지능 산업 관련 저가 매수세가 영향을 미치며 코스피가 급등했다. " * 5

ARTICLE_HTML = f"""<html><head><meta charset="utf-8"><title>t</title></head><body>
<header><nav>메뉴 홈 경제 정치</nav></header>
<div class="ad">광고</div>
<article><div id="article-body"><p>{PARA}</p><p>두 번째 문단입니다. {PARA}</p>
<p>광고</p><p>김가윤 기자</p></div></article>
<aside>많이 본 뉴스 1 2 3</aside><footer>Copyright</footer>
<script>var x = "스크립트 본문 아님";</script></body></html>"""

CHOSUN_HTML = """<html><body><h1>제목만 있는 HTML</h1><script>
Fusion.globalContent={"content_elements":[{"type":"text","content":"첫 문단 <b>강조</b> 내용입니다. %s"},
{"type":"image","url":"x"},{"type":"text","content":"둘째 문단입니다."}]};Fusion.globalContentConfig={};
</script></body></html>""" % (PARA,)


def issue(cid, title, sources):
    return {"cluster_id": cid, "title": title, "titles": [title], "outlets": sorted(n for n, _ in sources),
            "sources": [{"name": n, "url": u, "title": title, "snippet": f"{n} 요약문"} for n, u in sources]}


# ── 추출 ──────────────────────────────────────────────────────────────

def test_extract_body_takes_densest_block_and_drops_boilerplate():
    body = na.extract_body(ARTICLE_HTML)
    assert body.startswith("증권시장안정펀드") and "두 번째 문단입니다." in body
    assert "메뉴" not in body and "많이 본 뉴스" not in body and "스크립트" not in body
    assert "\n광고\n" not in f"\n{body}\n"


def test_extract_body_reads_chosun_fusion_json():
    body = na.extract_body(CHOSUN_HTML)
    assert body.startswith("첫 문단 강조 내용입니다.") and body.endswith("둘째 문단입니다.")
    assert "<b>" not in body


def test_extract_body_caps_length():
    huge = "<html><body><div>" + ("가나다라마바사 " * 10_000) + "</div></body></html>"
    assert len(na.extract_body(huge)) <= na.BODY_MAX_CHARS


def test_decode_html_uses_meta_charset():
    raw = '<html><head><meta charset="euc-kr"></head><body>한글</body></html>'.encode("euc-kr")
    assert "한글" in na.decode_html(raw)


# ── 수집 ──────────────────────────────────────────────────────────────

def make_get(pages, robots=None):
    calls = []

    def get(url, timeout):
        calls.append(url)
        if url.endswith("/robots.txt"):
            body = (robots or {}).get(url)
            return (200, body.encode()) if body is not None else (404, b"")
        if url in pages:
            status, html = pages[url]
            return status, html.encode("utf-8")
        return 404, b""
    return get, calls


def test_fetch_body_tries_sources_in_order_and_respects_robots():
    it = issue("c1", "코스피 급등", [("한겨레", "https://www.hani.co.kr/a"), ("연합뉴스", "https://www.yna.co.kr/b")])
    get, calls = make_get({"https://www.hani.co.kr/a": (200, ARTICLE_HTML), "https://www.yna.co.kr/b": (200, ARTICLE_HTML)},
                          robots={"https://www.hani.co.kr/robots.txt": "User-agent: *\nDisallow: /"})
    got = na.fetch_body(it, get)
    assert got["body_source"] == "article" and got["body_url"] == "https://www.yna.co.kr/b"
    assert "https://www.hani.co.kr/a" not in calls                    # robots 불허면 본문을 요청하지 않는다


def test_fetch_body_falls_back_to_rss_snippet():
    it = issue("c1", "코스피 급등", [("한겨레", "https://www.hani.co.kr/a")])
    get, _ = make_get({"https://www.hani.co.kr/a": (200, "<html><body><p>짧음</p></body></html>")})
    got = na.fetch_body(it, get)
    assert got == {"body": "한겨레 요약문", "body_source": "rss_snippet", "body_url": "https://www.hani.co.kr/a"}


def test_fetch_body_never_raises():
    def boom(url, timeout):
        raise OSError("연결 실패")
    got = na.fetch_body(issue("c1", "제목", [("SBS", "https://news.sbs.co.kr/a")]), boom)
    assert got["body_source"] == "rss_snippet"


# ── 보관 ──────────────────────────────────────────────────────────────

def picked_fixture():
    a = issue("c_a", "코스피 급등", [("한겨레", "https://www.hani.co.kr/a")])
    a = {**a, "popularity": {"score": 0.5, "hankyung_rank": None,
                             "youtube": {"views": 7732, "comments": 9, "videos": [{"channel": "SBS 뉴스", "title": "v", "url": "https://www.youtube.com/watch?v=x", "views": 7732, "comments": 9}]}}}
    b = issue("c_b", "국민연금 개혁", [("연합뉴스", "https://www.yna.co.kr/b")])
    return {"경제": [a], "부동산": [], "노후": [b]}


def test_archive_writes_jsonl_and_markdown_by_kst_date(tmp_path):
    get, _ = make_get({"https://www.hani.co.kr/a": (200, ARTICLE_HTML)})
    res = na.archive(picked_fixture(), "d_morning", NOW_MORNING, get=get, root=tmp_path)
    jsonl, md = tmp_path / "2026" / "2026-11-30.jsonl", tmp_path / "2026" / "2026-11-30.md"
    assert res == {"jsonl": str(jsonl), "md": str(md), "added": 2, "skipped": False}
    rows = [json.loads(l) for l in jsonl.read_text(encoding="utf-8").splitlines()]
    assert [(r["field"], r["cluster_id"], r["slot"]) for r in rows] == [("경제", "c_a", "아침"), ("노후", "c_b", "아침")]
    assert rows[0]["body_source"] == "article" and rows[0]["popularity"]["youtube"]["views"] == 7732
    assert rows[1]["body_source"] == "rss_snippet" and rows[1]["popularity"] is None
    text = md.read_text(encoding="utf-8")
    assert "외부 공유" in text and "## 아침" in text and "### 경제" in text and "유튜브 조회 7,732" in text


def test_archive_is_idempotent_per_digest_and_appends_new_slot(tmp_path):
    get, calls = make_get({"https://www.hani.co.kr/a": (200, ARTICLE_HTML)})
    na.archive(picked_fixture(), "d_morning", NOW_MORNING, get=get, root=tmp_path)
    n_calls = len(calls)
    again = na.archive(picked_fixture(), "d_morning", NOW_MORNING, get=get, root=tmp_path)
    assert again["skipped"] is True and again["added"] == 0 and len(calls) == n_calls   # 다시 받지 않는다
    na.archive(picked_fixture(), "d_evening", NOW_EVENING, get=get, root=tmp_path)
    rows = (tmp_path / "2026" / "2026-11-30.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 4
    text = (tmp_path / "2026" / "2026-11-30.md").read_text(encoding="utf-8")
    assert text.index("## 아침") < text.index("## 저녁")


def test_archive_keeps_existing_lines_even_if_broken(tmp_path):
    day = tmp_path / "2026"
    day.mkdir()
    (day / "2026-11-30.jsonl").write_text('깨진 줄\n{"digest_id": "old", "field": "경제", "slot": "아침", "title": "옛 기사"}\n', encoding="utf-8")
    get, _ = make_get({})
    res = na.archive({"경제": [issue("c_z", "새 기사", [("SBS", "https://news.sbs.co.kr/z")])]}, "d_new", NOW_EVENING, get=get, root=tmp_path)
    assert res["added"] == 1
    lines = (day / "2026-11-30.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "깨진 줄" and len(lines) == 3              # 보관 데이터는 지우지 않는다(깨진 줄도 원문 그대로)
    assert "옛 기사" in (day / "2026-11-30.md").read_text(encoding="utf-8")


# ── 리뷰 반영 (정확성·보안 1차) ─────────────────────────────────────────

def snippet_issue(cid, text):
    return {"cluster_id": cid, "title": "제목", "titles": ["제목"], "outlets": ["SBS"],
            "sources": [{"name": "SBS", "url": "https://news.sbs.co.kr/x", "title": "제목", "snippet": text}]}


def test_line_separator_chars_do_not_break_dedup(tmp_path):
    get, _ = make_get({})
    for ch in (" ", " ", "\x85"):
        picked = {"경제": [snippet_issue("c1", f"앞{ch}뒤")]}
        na.archive(picked, f"d{ord(ch)}", NOW_EVENING, get=get, root=tmp_path)
        again = na.archive(picked, f"d{ord(ch)}", NOW_EVENING, get=get, root=tmp_path)
        assert again["skipped"] is True, repr(ch)
    raw = (tmp_path / "2026" / "2026-11-30.jsonl").read_bytes()
    assert raw.count(b"\n") == 3


def test_existing_invalid_bytes_are_preserved(tmp_path):
    day = tmp_path / "2026"
    day.mkdir()
    (day / "2026-11-30.jsonl").write_bytes(b"\xff\xfebroken\n")
    get, _ = make_get({})
    na.archive({"경제": [snippet_issue("c1", "본문")]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    assert (day / "2026-11-30.jsonl").read_bytes().startswith(b"\xff\xfebroken\n")


def test_archive_never_raises_on_bad_input(tmp_path):
    get, _ = make_get({})
    assert "error" in na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", "garbage", get=get, root=tmp_path)
    res = na.archive({"경제": [{"title": "cluster_id 없음", "sources": ["문자열"]}, snippet_issue("c2", "정상")]},
                     "d2", NOW_EVENING, get=get, root=tmp_path)
    assert res["added"] == 1                                         # 깨진 이슈만 건너뛴다


def test_naive_now_is_treated_as_utc(tmp_path):
    get, _ = make_get({})
    res = na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", "2026-11-30T16:30:00", get=get, root=tmp_path)
    assert res["jsonl"].endswith("2026-12-01.jsonl")                 # UTC 16:30 = KST 다음날 01:30


def test_empty_selection_writes_nothing(tmp_path):
    get, _ = make_get({})
    res = na.archive({"경제": [], "노후": []}, "d1", NOW_EVENING, get=get, root=tmp_path)
    assert res["added"] == 0 and not (tmp_path / "2026").exists()


def test_markdown_is_rebuilt_when_missing_on_skip(tmp_path):
    get, _ = make_get({})
    res = na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    (tmp_path / "2026" / "2026-11-30.md").unlink()
    na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    assert (tmp_path / "2026" / "2026-11-30.md").exists() and res["added"] == 1


def test_markdown_fences_external_text_and_checks_links(tmp_path):
    get, _ = make_get({})
    evil = snippet_issue("c1", "## 아침 · `가짜`\n```\n<img src=x onerror=1> [x](javascript:alert(1))")
    evil["sources"][0]["url"] = "https://news.sbs.co.kr/a) [가짜](https://evil.example"
    na.archive({"경제": [evil]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    md = (tmp_path / "2026" / "2026-11-30.md").read_text(encoding="utf-8")
    import re as _re
    outside = _re.sub(r"(`{3,})text\n.*?\n\1", "", md, flags=_re.S)  # 펜스(코드 블록) 밖 구조만
    assert outside.count("\n## ") == 1                               # 본문이 회차 제목을 위조하지 못한다
    assert "](https://news.sbs.co.kr/a)" not in md                   # 괄호·공백 든 URL은 링크로 만들지 않는다
    body_start = md.index("````")                                    # 본문 안 ``` 보다 긴 펜스
    assert "<img" in md[body_start:]


def test_comment_blocks_are_not_chosen_as_body():
    html = (f'<html><body><article><p>{"본문 문장입니다. " * 25}</p></article>'
            f'<div class="comment-list">{"댓글 내용입니다. " * 40}</div></body></html>')
    assert na.extract_body(html).startswith("본문 문장입니다.")


def test_sibling_short_paragraph_divs_fall_back_honestly():
    """알려진 한계: 짧은 형제 블록 본문은 한 블록만 잡힌다 → 200자 미만이라 rss_snippet으로 정직하게 표시된다."""
    paras = "".join(f"<div>{k}번째 문단은 이렇게 팔십 자 정도 되는 길이로 이어집니다. 내용이 계속 이어집니다.</div>" for k in range(10))
    html = f"<html><body><nav>메뉴</nav><div id='body'>{paras}</div></body></html>"
    it = {"cluster_id": "c1", "title": "t", "sources": [{"name": "SBS", "url": "https://news.sbs.co.kr/s", "snippet": "요약"}]}
    get, _ = make_get({"https://news.sbs.co.kr/s": (200, html)})
    assert na.fetch_body(it, get)["body_source"] == "rss_snippet"


def test_deeply_nested_html_gives_up_quickly():
    import time as _t
    html = "<html><body>" + "<div>" * 20_000 + "본문" + "</body></html>"
    start = _t.monotonic()
    assert na.extract_body(html) == ""
    assert _t.monotonic() - start < 3


# ── SSRF 방어 ──────────────────────────────────────────────────────────

def test_article_url_allowlist():
    ok = ["https://www.yna.co.kr/view/AKR1", "https://news.sbs.co.kr/news/endPage.do?news_id=N1",
          "https://www.chosun.com/economy/x/", "http://www.khan.co.kr/article/1/"]
    bad = ["file:///etc/passwd", "ftp://www.yna.co.kr/x", "http://127.0.0.1:11434/api/tags", "http://ollama:11434/",
           "http://169.254.169.254/latest/meta-data/", "https://yna.co.kr.evil.example/x", "https://evilyna.co.kr/x",
           "https://user@www.yna.co.kr@evil.example/", "data:text/html,hi"]
    assert all(na.is_allowed_article_url(u) for u in ok)
    assert not any(na.is_allowed_article_url(u) for u in bad)


def test_fetch_body_never_requests_disallowed_url():
    it = {"cluster_id": "c1", "title": "t", "sources": [{"name": "x", "url": "http://ollama:11434/api/tags", "snippet": "요약"}]}
    get, calls = make_get({})
    got = na.fetch_body(it, get)
    assert calls == [] and got["body_source"] == "rss_snippet"


def test_redirect_to_disallowed_host_is_refused():
    import urllib.error
    import pytest
    handler = na._AllowlistRedirect()
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(None, None, 302, "Found", {}, "http://ollama:11434/api/tags")


# ── 리뷰 반영 (보안 2차·정확성 2차) ─────────────────────────────────────

def test_isolated_extraction_kills_pathological_html_quickly():
    """HTMLParser 내부 이차 시간(<!-- 반복 등)은 파서 안의 상한으로 못 끊는다 → 별도 프로세스 시간 상한으로 끊는다."""
    import time as _t
    start = _t.monotonic()
    assert na.extract_body_isolated("<!--" * 300_000, timeout=1.0) == ""
    assert _t.monotonic() - start < 4


def test_isolated_extraction_returns_same_body_as_in_process():
    assert na.extract_body_isolated(ARTICLE_HTML) == na.extract_body(ARTICLE_HTML)


def test_chosun_tag_strip_is_linear_on_many_lt():
    import time as _t
    html = 'Fusion.globalContent={"content_elements":[{"type":"text","content":"' + "<" * 200_000 + '본문"}]};'
    start = _t.monotonic()
    na.extract_body(html)
    assert _t.monotonic() - start < 2


def test_one_bad_issue_does_not_block_others(tmp_path):
    get, _ = make_get({})
    bad = snippet_issue("c_bad", "x")
    bad["title"] = "a\ud800b"                                       # 짝 없는 서로게이트
    odd = {**snippet_issue("c_odd", "y"), "popularity": {"youtube": {"views": "1.2만", "comments": None}}}
    res = na.archive({"경제": [bad, snippet_issue("c_ok", "z"), odd]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    assert res["added"] == 3 and "error" not in res
    assert (tmp_path / "2026" / "2026-11-30.md").exists()


def test_snippet_fallback_is_capped_and_control_chars_removed():
    get, _ = make_get({})
    it = snippet_issue("c1", "가" * 30_000 + "\x1b[31m‮")
    got = na.fetch_body(it, get)
    assert len(got["body"]) <= na.BODY_MAX_CHARS
    assert "\x1b" not in na._clean("앞\x1b[31m뒤‮​끝") and "‮" not in na._clean("a‮b")


def test_url_ports_and_downgrade_are_refused():
    import urllib.error
    import urllib.request
    import pytest
    assert not na.is_allowed_article_url("https://www.yna.co.kr:6379/x")
    assert na.is_allowed_article_url("https://www.yna.co.kr:443/x")
    req = urllib.request.Request("https://www.yna.co.kr/a")
    with pytest.raises(urllib.error.URLError):
        na._AllowlistRedirect().redirect_request(req, None, 302, "Found", {}, "http://www.yna.co.kr/a")


def test_embedded_ipv4_in_ipv6_is_checked(monkeypatch):
    import socket
    import urllib.error
    import pytest
    for addr in ("2002:7f00:1::", "::ffff:127.0.0.1", "64:ff9b::7f00:1"):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, _x=addr, **k: [(socket.AF_INET6, 1, 6, "", (_x, 443, 0, 0))])
        with pytest.raises(urllib.error.URLError):
            na._assert_public("https://www.yna.co.kr/x")


def test_busy_lock_is_not_reported_as_done(tmp_path):
    import fcntl
    get, _ = make_get({})
    tmp_path.mkdir(exist_ok=True)
    with open(tmp_path / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        res = na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    assert res["busy"] is True and res["skipped"] is False and res["added"] == 0


# ── Phase 4A 보강 ──────────────────────────────────────────────────────

def test_isolated_memory_cap_is_512mb():
    assert na.ISOLATED_MEM_BYTES == 512 * 1024 * 1024


def test_isolated_child_sets_limits_itself_and_gets_minimal_env(monkeypatch):
    """preexec_fn(스레드와 함께 쓰면 교착 위험) 대신 자식이 진입부에서 상한을 건다. 부모 환경 변수는 넘기지 않는다."""
    import subprocess as _sp
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return _sp.CompletedProcess(cmd, 0, b"ok", b"")

    monkeypatch.setenv("YOUTUBE_API_KEY", "secret-value")
    monkeypatch.setattr(na.subprocess, "run", fake_run)
    assert na.extract_body_isolated("<p>x</p>") == "ok"
    assert "preexec_fn" not in seen
    assert "YOUTUBE_API_KEY" not in seen["env"] and set(seen["env"]) <= {"PATH", "LC_ALL"}


def test_child_limits_report_failure(monkeypatch, capsys):
    def boom(*a):
        raise ValueError("no")
    monkeypatch.setattr(na.resource, "setrlimit", boom)
    na._child_limits()
    assert "상한" in capsys.readouterr().err


def test_isolated_child_is_actually_memory_limited():
    """자식 안에서 상한보다 큰 할당은 실패해야 한다(Linux만 RLIMIT_AS가 듣는다)."""
    import sys as _s
    import pytest
    if not _s.platform.startswith("linux"):
        pytest.skip("RLIMIT_AS는 Linux에서만 확인")
    import subprocess as _sp
    code = ("import sys; sys.path.insert(0, %r); import news_archive as na; na._child_limits(); "
            "b = bytearray(700 * 1024 * 1024)") % str(na.HERE)
    proc = _sp.run([_s.executable, "-I", "-c", code], capture_output=True, timeout=30)
    assert proc.returncode != 0 and b"MemoryError" in proc.stderr


def test_more_non_public_ranges_are_refused():
    for addr in ("224.0.0.251", "ff02::1", "ff0e::1", "::8.8.8.8", "::ffff:8.8.8.8", "fec0::1"):
        assert not na._is_public_ip(addr), addr
    assert na._is_public_ip("8.8.8.8") and na._is_public_ip("2001:4860:4860::8888")


def test_invisible_and_tag_chars_are_removed_from_body_and_titles():
    bad = "a؜b⁠c⁤d﻿e\U000e0041f"
    assert na._clean(bad) == "abcdef"
    assert na._md_inline(bad) == "abcdef"
    assert na._md_inline("x‮y") == "xy"


def test_skip_path_reports_markdown_failure(tmp_path, monkeypatch):
    get, _ = make_get({})
    na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    (tmp_path / "2026" / "2026-11-30.md").unlink()
    monkeypatch.setattr(na, "render_markdown", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    res = na.archive({"경제": [snippet_issue("c1", "x")]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    assert res["skipped"] is True and res.get("md_error") is True


def test_missing_comment_count_renders_as_zero():
    assert na._popularity_line({"youtube": {"views": 10, "comments": None}}) == "유튜브 조회 10·댓글 0"


# ── Phase 4A 리뷰 반영 ─────────────────────────────────────────────────

def test_child_stderr_is_logged_by_parent(monkeypatch, caplog):
    import logging
    import subprocess as _sp
    monkeypatch.setattr(na.subprocess, "run",
                        lambda cmd, **kw: _sp.CompletedProcess(cmd, 0, b"ok", "메모리 상한 설정 실패".encode()))
    with caplog.at_level(logging.WARNING, logger=na.log.name):
        assert na.extract_body_isolated("<p>x</p>") == "ok"
    assert "상한 설정 실패" in caplog.text


def test_child_limits_return_false_on_failure(monkeypatch):
    monkeypatch.setattr(na.resource, "setrlimit", lambda *a: (_ for _ in ()).throw(OSError("no")))
    assert na._child_limits() is False


def test_child_refuses_to_parse_without_limits_on_linux(monkeypatch):
    monkeypatch.setattr(na, "_child_limits", lambda: False)
    monkeypatch.setattr(na.sys, "platform", "linux")
    assert na._child_must_stop() is True
    monkeypatch.setattr(na.sys, "platform", "darwin")
    assert na._child_must_stop() is False


def test_siit_and_isatap_embedded_ipv4_are_refused():
    for addr in ("::ffff:0:7f00:1", "2001:db8::200:5efe:7f00:1", "2606:4700::5efe:a00:1"):
        assert not na._is_public_ip(addr), addr


def test_more_invisible_chars_removed_and_jsonl_titles_scrubbed(tmp_path):
    for ch in ("\u00ad", "\u034f", "\u180b", "\u206a", "\u3164", "\ufe0f", "\ufff9", "\U000e0100"):
        assert na._clean("a" + ch + "b") == "ab", repr(ch)
    get, _ = make_get({})
    it = snippet_issue("c1", "x")
    it["title"] = "제\u202e목"
    it["sources"][0]["name"] = "언\u2066론"
    it["popularity"] = {"youtube": {"views": 1, "comments": 1, "videos": [{"title": "영\u200f상"}]}}
    na.archive({"경제": [it]}, "d1", NOW_EVENING, get=get, root=tmp_path)
    row = json.loads((tmp_path / "2026" / "2026-11-30.jsonl").read_text(encoding="utf-8"))
    assert row["title"] == "제목" and row["sources"][0]["name"] == "언론"
    assert row["popularity"]["youtube"]["videos"][0]["title"] == "영상"


def test_md_inline_turns_cr_into_space():
    assert na._md_inline("a\rb\x0bc") == "a b c"


def test_link_ending_in_backslash_is_not_linked():
    assert "링크 생략" in na._md_link("x", "https://www.yna.co.kr/a\\")


def test_host_must_be_plain_ascii_labels():
    for url in ("http://evil.com\\.yna.co.kr/x", "https://www.yna.co.kr%2e/x", "https://ww w.yna.co.kr/x",
                "https://www.yna.co.kr./x", "https://xn--evil_.yna.co.kr/x"):
        assert not na.is_allowed_article_url(url), url
    assert na.is_allowed_article_url("https://news.sbs.co.kr/news/endPage.do?news_id=N1")


def test_non_ascii_url_is_refused_even_if_lowercase_maps_to_ascii():
    assert not na.is_allowed_article_url("https://www.Korea.chosun.com/x")   # KELVIN SIGN K


def test_archive_stops_network_after_time_budget(tmp_path):
    """총 예산을 넘기면 남은 이슈는 네트워크 없이 RSS 요약문으로 기록한다(cron 제한 안에서 끝나게)."""
    pages = {"https://www.hani.co.kr/a": (200, ARTICLE_HTML), "https://www.yna.co.kr/b": (200, ARTICLE_HTML)}
    get, calls = make_get(pages)
    ticks = iter([0, 0, 1000, 1000, 1000, 1000])
    a = issue("c_a", "코스피 급등", [("한겨레", "https://www.hani.co.kr/a")])
    b = issue("c_b", "국민연금 개혁", [("연합뉴스", "https://www.yna.co.kr/b")])
    res = na.archive({"경제": [a, b]}, "d1", NOW_EVENING, get=get, root=tmp_path,
                     budget_s=600, clock=lambda: next(ticks, 1000))
    rows = [json.loads(l) for l in (tmp_path / "2026" / "2026-11-30.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["body_source"] for r in rows] == ["article", "rss_snippet"]
    assert not any("yna.co.kr/b" in c for c in calls) and res["over_budget"] is True


def test_over_budget_only_when_something_was_skipped(tmp_path):
    get, _ = make_get({"https://www.hani.co.kr/a": (200, ARTICLE_HTML)})
    ticks = iter([0, 0, 1000])          # 시작, 첫 출처 확인(통과), 끝 시점은 초과지만 건너뛴 기사 없음
    a = issue("c_a", "코스피 급등", [("한겨레", "https://www.hani.co.kr/a")])
    res = na.archive({"경제": [a]}, "d1", NOW_EVENING, get=get, root=tmp_path, budget_s=600,
                     clock=lambda: next(ticks, 1000))
    assert res["added"] == 1 and "over_budget" not in res
