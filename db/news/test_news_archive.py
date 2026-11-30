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
    it = issue("c1", "코스피 급등", [("한겨레", "https://hani.example/a"), ("연합뉴스", "https://yna.example/b")])
    get, calls = make_get({"https://hani.example/a": (200, ARTICLE_HTML), "https://yna.example/b": (200, ARTICLE_HTML)},
                          robots={"https://hani.example/robots.txt": "User-agent: *\nDisallow: /"})
    got = na.fetch_body(it, get)
    assert got["body_source"] == "article" and got["body_url"] == "https://yna.example/b"
    assert "https://hani.example/a" not in calls                    # robots 불허면 본문을 요청하지 않는다


def test_fetch_body_falls_back_to_rss_snippet():
    it = issue("c1", "코스피 급등", [("한겨레", "https://hani.example/a")])
    get, _ = make_get({"https://hani.example/a": (200, "<html><body><p>짧음</p></body></html>")})
    got = na.fetch_body(it, get)
    assert got == {"body": "한겨레 요약문", "body_source": "rss_snippet", "body_url": "https://hani.example/a"}


def test_fetch_body_never_raises():
    def boom(url, timeout):
        raise OSError("연결 실패")
    got = na.fetch_body(issue("c1", "제목", [("SBS", "https://sbs.example/a")]), boom)
    assert got["body_source"] == "rss_snippet"


# ── 보관 ──────────────────────────────────────────────────────────────

def picked_fixture():
    a = issue("c_a", "코스피 급등", [("한겨레", "https://hani.example/a")])
    a = {**a, "popularity": {"score": 0.5, "hankyung_rank": None,
                             "youtube": {"views": 7732, "comments": 9, "videos": [{"channel": "SBS 뉴스", "title": "v", "url": "https://www.youtube.com/watch?v=x", "views": 7732, "comments": 9}]}}}
    b = issue("c_b", "국민연금 개혁", [("연합뉴스", "https://yna.example/b")])
    return {"경제": [a], "부동산": [], "노후": [b]}


def test_archive_writes_jsonl_and_markdown_by_kst_date(tmp_path):
    get, _ = make_get({"https://hani.example/a": (200, ARTICLE_HTML)})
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
    get, calls = make_get({"https://hani.example/a": (200, ARTICLE_HTML)})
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
    res = na.archive({"경제": [issue("c_z", "새 기사", [("SBS", "https://sbs.example/z")])]}, "d_new", NOW_EVENING, get=get, root=tmp_path)
    assert res["added"] == 1
    lines = (day / "2026-11-30.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "깨진 줄" and len(lines) == 3              # 보관 데이터는 지우지 않는다(깨진 줄도 원문 그대로)
    assert "옛 기사" in (day / "2026-11-30.md").read_text(encoding="utf-8")
