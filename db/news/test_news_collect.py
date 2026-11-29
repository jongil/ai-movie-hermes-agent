"""수집 오케스트레이션 테스트: 소스 검증·robots·실패 격리·스로틀·종단 실행 (가짜 HTTP)."""
from http.client import IncompleteRead, InvalidURL
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import news_collect as nc

NOW = "2026-11-29T00:00:00+00:00"


def rss(*items):
    """items: (title, url, desc) 또는 (title, url, desc, pubDate)."""
    def one(it):
        date = f"<pubDate>{it[3]}</pubDate>" if len(it) > 3 else ""
        return f"<item><title>{it[0]}</title><link>{it[1]}</link><description>{it[2]}</description>{date}</item>"
    return f"<rss><channel>{''.join(one(i) for i in items)}</channel></rss>".encode()


class FakeHttp:
    """url → (status, body) 또는 예외. 호출 기록을 남긴다."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        res = self.routes.get(url, (404, b""))
        if isinstance(res, Exception):
            raise res
        return res


def src(sid, url):
    return {"id": sid, "name": sid.upper(), "url": url, "field": "경제", "leaning": "중도"}


# ---- 소스 검증 ----

def test_load_sources_validates_and_returns_list(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps([src("a", "https://a.com/rss")]), encoding="utf-8")
    assert nc.load_sources(p)[0]["id"] == "a"


@pytest.mark.parametrize("bad", [
    [{"id": "a", "url": "https://a.com/rss"}],                       # 필수 필드 누락
    [src("a", "ftp://a.com/rss")],                                     # http(s) 아님
    [src("a", "https://a.com/1"), src("a", "https://a.com/2")],        # id 중복
])
def test_load_sources_rejects_invalid(tmp_path, bad):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError):
        nc.load_sources(p)


def test_repo_sources_json_is_valid():
    sources = nc.load_sources(nc.SOURCES_PATH)
    assert len(sources) >= 5
    assert all(s["url"].startswith("https://") for s in sources)


# ---- robots ----

def test_robots_missing_file_allows():
    http = FakeHttp({"https://a.com/robots.txt": (404, b"")})
    assert nc.RobotsCache(http).allowed("https://a.com/rss") is True


def test_robots_disallow_rule_blocks():
    http = FakeHttp({"https://a.com/robots.txt": (200, b"User-agent: *\nDisallow: /\n")})
    assert nc.RobotsCache(http).allowed("https://a.com/rss") is False


def test_robots_network_error_blocks_conservatively():
    http = FakeHttp({"https://a.com/robots.txt": OSError("down")})
    assert nc.RobotsCache(http).allowed("https://a.com/rss") is False


def test_robots_server_error_blocks():
    http = FakeHttp({"https://a.com/robots.txt": (503, b"")})
    assert nc.RobotsCache(http).allowed("https://a.com/rss") is False


def test_robots_fetched_once_per_host():
    http = FakeHttp({"https://a.com/robots.txt": (404, b"")})
    cache = nc.RobotsCache(http)
    cache.allowed("https://a.com/rss1")
    cache.allowed("https://a.com/rss2")
    assert http.calls.count("https://a.com/robots.txt") == 1


# ---- 수집 ----

def test_collect_isolates_failing_source_and_records_errors():
    http = FakeHttp({
        "https://a.com/rss": (200, rss(("A1", "https://a.com/1", "d"))),
        "https://b.com/rss": OSError("timeout"),
        "https://c.com/rss": (500, b""),
        "https://d.com/rss": (200, b"<html>not xml"),
    })
    sources = [src(x, f"https://{x}.com/rss") for x in "abcd"]
    res = nc.collect(sources, http, NOW, sleep=lambda s: None)
    assert [a["title"] for a in res["articles"]] == ["A1"]
    assert set(res["errors"]) == {"b", "c", "d"}


def test_collect_skips_robots_disallowed_source():
    http = FakeHttp({
        "https://a.com/robots.txt": (200, b"User-agent: *\nDisallow: /\n"),
        "https://a.com/rss": (200, rss(("A1", "https://a.com/1", "d"))),
    })
    res = nc.collect([src("a", "https://a.com/rss")], http, NOW, sleep=lambda s: None)
    assert res["articles"] == []
    assert res["errors"]["a"].startswith("robots")
    assert "https://a.com/rss" not in http.calls


def test_collect_throttles_requests_to_same_host():
    http = FakeHttp({u: (200, rss()) for u in ("https://a.com/r1", "https://a.com/r2")})
    slept = []
    nc.collect([src("x", "https://a.com/r1"), src("y", "https://a.com/r2")], http, NOW,
               sleep=slept.append, clock=lambda: 0.0)
    assert slept and max(slept) == pytest.approx(nc.HOST_INTERVAL_S)


def test_collect_canonicalizes_urls():
    http = FakeHttp({"https://a.com/rss": (200, rss(("A1", "https://a.com/1?utm_source=rss", "d")))})
    res = nc.collect([src("a", "https://a.com/rss")], http, NOW, sleep=lambda s: None)
    assert res["articles"][0]["url"] == "https://a.com/1"


def test_collect_flags_stale_feed_and_drops_its_articles():
    # JTBC 실측(2026-11-29): 피드가 2024-10-29에서 갱신 중단. 오래된 기사만 있으면 소스 오류로 본다.
    http = FakeHttp({"https://a.com/rss": (200, rss(("옛 기사", "https://a.com/1", "d", "Tue, 29 Oct 2024 23:30:00 +0900")))})
    res = nc.collect([src("a", "https://a.com/rss")], http, NOW, sleep=lambda s: None)
    assert res["articles"] == []
    assert res["errors"]["a"].startswith("갱신 중단")


def test_collect_clears_future_published_but_keeps_article():
    http = FakeHttp({"https://a.com/rss": (200, rss(
        ("미래 시각", "https://a.com/1", "d", "Sun, 29 Nov 2026 03:00:00 +0000"),
        ("정상", "https://a.com/2", "d", "Sat, 28 Nov 2026 23:00:00 +0000"),
    ))})
    res = nc.collect([src("a", "https://a.com/rss")], http, NOW, sleep=lambda s: None)
    got = {a["title"]: a["published"] for a in res["articles"]}
    assert got == {"미래 시각": None, "정상": "2026-11-28T23:00:00+00:00"}


@pytest.mark.parametrize("exc", [IncompleteRead(b"x"), InvalidURL("bad"),
                                 ValueError("too large")])
def test_collect_isolates_non_oserror_failures(exc):
    http = FakeHttp({"https://a.com/rss": exc,
                     "https://b.com/rss": (200, rss(("B1", "https://b.com/1", "d")))})
    res = nc.collect([src("a", "https://a.com/rss"), src("b", "https://b.com/rss")], http, NOW,
                     sleep=lambda s: None)
    assert [x["title"] for x in res["articles"]] == ["B1"]
    assert "a" in res["errors"]


def test_robots_http_exception_blocks_conservatively():
    http = FakeHttp({"https://a.com/robots.txt": IncompleteRead(b"")})
    assert nc.RobotsCache(http).allowed("https://a.com/rss") is False


def test_robots_uses_simple_token_for_agent_specific_rules():
    body = b"User-agent: siasa-news-digest\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    http = FakeHttp({"https://a.com/robots.txt": (200, body)})
    assert nc.RobotsCache(http).allowed("https://a.com/rss") is False


def test_collect_spaces_robots_and_feed_requests_on_same_host():
    t = {"now": 0.0}
    slept = []

    def sleep(s):
        slept.append(s)
        t["now"] += s

    http = FakeHttp({"https://a.com/robots.txt": (404, b""), "https://a.com/rss": (200, rss())})
    nc.collect([src("a", "https://a.com/rss")], http, NOW, sleep=sleep, clock=lambda: t["now"])
    assert http.calls == ["https://a.com/robots.txt", "https://a.com/rss"]
    assert slept == [pytest.approx(nc.HOST_INTERVAL_S)]


def test_collect_stops_at_deadline_and_records_skipped_sources():
    t = {"now": 0.0}

    def get(url, timeout):
        t["now"] += 50.0                      # 요청마다 50초 걸리는 느린 서버
        return (404, b"") if url.endswith("robots.txt") else (200, rss())

    sources = [src(x, f"https://{x}.com/rss") for x in "abc"]
    res = nc.collect(sources, get, NOW, sleep=lambda s: None, clock=lambda: t["now"], deadline_s=90)
    assert res["errors"]["c"].startswith("데드라인")
    assert "a" not in res["errors"]


def test_run_skips_when_another_run_holds_the_lock(tmp_path):
    import fcntl
    sp = tmp_path / "sources.json"
    sp.write_text(json.dumps([src("a", "https://a.com/rss")]), encoding="utf-8")
    store = tmp_path / "articles.jsonl"
    with open(nc.lock_path(store), "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        res = nc.run(store, sp, FakeHttp({}), NOW, sleep=lambda s: None)
    assert res == {"skipped": "다른 수집이 실행 중"}
    assert not store.exists()


def test_collect_caps_request_timeout_by_remaining_deadline():
    # PR #30 리뷰(LOW): 마지막 소스가 데드라인 직전에 시작해도 요청 시간이 남은 시간 안으로 묶인다.
    t = {"now": 0.0}
    timeouts = []

    def get(url, timeout):
        timeouts.append((url, timeout))
        if url == "https://a.com/rss":
            t["now"] = 87.0                  # a 수집이 끝나면 87초 경과
        return (404, b"") if url.endswith("robots.txt") else (200, rss())

    sources = [src("a", "https://a.com/rss"), src("b", "https://b.com/rss")]
    nc.collect(sources, get, NOW, sleep=lambda s: None, clock=lambda: t["now"], deadline_s=90)
    b_calls = [to for u, to in timeouts if u.startswith("https://b.com")]
    assert b_calls and all(to <= 3.0 for to in b_calls)


def test_http_get_read_deadline_follows_short_timeout(local_server):
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        nc.http_get(f"{local_server}/drip", 0.4)
    assert time.monotonic() - t0 < 3.0


# ---- 종단 ----

def test_run_writes_store_dedupes_on_second_run_and_clusters(tmp_path):
    sp = tmp_path / "sources.json"
    sp.write_text(json.dumps([src("a", "https://a.com/rss"), src("b", "https://b.com/rss")]), encoding="utf-8")
    store = tmp_path / "articles.jsonl"
    http = FakeHttp({
        "https://a.com/rss": (200, rss(("국민연금 적립금… 석달새 202조 줄어", "https://a.com/1", "d"))),
        "https://b.com/rss": (200, rss(("국민연금, 석달 새 적립금 202조 줄어", "https://b.com/9", "d"))),
    })
    first = nc.run(store, sp, http, NOW, sleep=lambda s: None)
    assert (first["added"], first["total"], first["errors"]) == (2, 2, {})
    recs = [json.loads(x) for x in store.read_text(encoding="utf-8").splitlines()]
    assert recs[0]["cluster_id"] == recs[1]["cluster_id"]
    assert all(r["id"] for r in recs)
    second = nc.run(store, sp, http, NOW, sleep=lambda s: None)
    assert (second["added"], second["total"]) == (0, 2)


def test_run_prunes_old_records(tmp_path):
    sp = tmp_path / "sources.json"
    sp.write_text(json.dumps([src("a", "https://a.com/rss")]), encoding="utf-8")
    store = tmp_path / "articles.jsonl"
    store.write_text(json.dumps({"id": "old", "url": "https://a.com/old", "title": "옛 기사",
                                 "fetched_at": "2026-10-01T00:00:00+00:00", "cluster_id": "c1"},
                                ensure_ascii=False) + "\n", encoding="utf-8")
    http = FakeHttp({"https://a.com/rss": (200, rss())})
    res = nc.run(store, sp, http, NOW, sleep=lambda s: None)
    assert res["total"] == 0


def test_parse_args_run_and_list():
    assert nc._parse_args(["run"]).cmd == "run"
    a = nc._parse_args(["list", "--hours", "6", "--limit", "3"])
    assert (a.cmd, a.hours, a.limit) == ("list", 6, 3)


# ---- http_get 실제 동작 (localhost 서버) ----

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 테스트 출력 조용히
        pass

    def do_GET(self):
        if self.path == "/ftp-redirect":
            self.send_response(302)
            self.send_header("Location", "ftp://127.0.0.1/x")
            self.end_headers()
        elif self.path == "/drip":
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(1000):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            body = b"<rss><channel></channel></rss>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture
def local_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_http_get_reads_normal_response(local_server):
    status, body = nc.http_get(f"{local_server}/ok", 5)
    assert status == 200 and body.startswith(b"<rss>")


def test_http_get_refuses_redirect_to_non_http_scheme(local_server):
    # 기본 urllib은 ftp로 따라가서 접속 실패(OSError)가 난다. 거부 사유 메시지로 구분한다.
    with pytest.raises(OSError, match="리다이렉트 거부"):
        nc.http_get(f"{local_server}/ftp-redirect", 5)


def test_http_get_enforces_total_read_deadline(local_server, monkeypatch):
    monkeypatch.setattr(nc, "READ_DEADLINE_S", 0.5)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        nc.http_get(f"{local_server}/drip", 5)
    assert time.monotonic() - t0 < 3.0
