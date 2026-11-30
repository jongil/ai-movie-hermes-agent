"""인기 신호 테스트: 유튜브 뉴스 채널 업로드 매칭 + 한경 랭킹 + 점수 + 할당량·키 처리 (네트워크 없음)."""
import json
import logging
from urllib.parse import parse_qs, urlsplit

import news_popularity as np_

NOW = "2026-11-30T11:00:00+00:00"
KEY = "AIzaFAKEKEY1234567890"


def issue(cid, title, outlets=("연합뉴스", "경향신문"), urls=None):
    urls = urls or [f"https://{o}.example/{cid}" for o in outlets]
    return {"cluster_id": cid, "title": title, "titles": [title], "outlets": sorted(outlets),
            "sources": [{"name": o, "url": u, "title": title, "snippet": ""} for o, u in zip(outlets, urls)]}


# ── 키 ────────────────────────────────────────────────────────────────

def test_load_api_key_prefers_env_then_file_and_strips_quotes(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text('OTHER=1\nYOUTUBE_API_KEY="file-key"\n', encoding="utf-8")
    assert np_.load_api_key({"YOUTUBE_API_KEY": "env-key"}, env_file) == "env-key"
    assert np_.load_api_key({}, env_file) == "file-key"
    assert np_.load_api_key({}, tmp_path / "missing.env") is None
    env_file.write_text("YOUTUBE_API_KEY=\n", encoding="utf-8")
    assert np_.load_api_key({}, env_file) is None


def test_redact_removes_key_from_any_message():
    assert KEY not in np_.redact(f"https://x/?key={KEY} 실패", KEY)
    assert np_.redact("메시지", None) == "메시지"


# ── 한경 랭킹 ──────────────────────────────────────────────────────────

RANKING_HTML = """
<ul class="ranking-news-list">
<li><em class="rank txt-num">1</em><h2 class="news-tit"><a href="https://www.hankyung.com/article/2026113000001">집값 내가 올렸냐</a></h2></li>
<li><em class="rank txt-num">2</em><h2 class="news-tit"><a href="https://www.hankyung.com/article/202611300002i">코스피 6% 급등 마감</a></h2></li>
<li><em class="rank txt-num">2</em><h2 class="news-tit"><a href="https://www.hankyung.com/article/202611300002i">중복 링크</a></h2></li>
</ul>"""


def test_parse_hankyung_ranking_reads_rank_url_title_once():
    ranking = np_.parse_hankyung_ranking(RANKING_HTML)
    assert ranking == [(1, "https://www.hankyung.com/article/2026113000001", "집값 내가 올렸냐"),
                       (2, "https://www.hankyung.com/article/202611300002i", "코스피 6% 급등 마감")]


def test_rank_signal_matches_by_url_then_title():
    ranking = np_.parse_hankyung_ranking(RANKING_HTML)
    by_url = issue("c1", "전혀 다른 제목", outlets=("한국경제", "연합뉴스"),
                   urls=["https://www.hankyung.com/article/202611300002i", "https://yna.example/1"])
    by_title = issue("c2", "코스피 6% 급등 마감")
    none = issue("c3", "동국제강 사장 승진")
    assert np_.rank_signal(by_url, ranking) == 2
    assert np_.rank_signal(by_title, ranking) == 2
    assert np_.rank_signal(none, ranking) is None


# ── 유튜브 매칭 ────────────────────────────────────────────────────────

VIDEOS = [{"channel": "SBS 뉴스", "id": "v1", "title": "10월 소비·생산·투자 트리플 감소…소매판매 최대 폭"},
          {"channel": "JTBC News", "id": "v2", "title": "10월 생산·소비·투자 두달만에 트리플 감소…반도체 부진"},
          {"channel": "YTN", "id": "v3", "title": "조혜련 8kg 감량 비결"}]
STATS = {"v1": {"views": 3263, "comments": 12}, "v2": {"views": 3309, "comments": 8}, "v3": {"views": 99999, "comments": 99}}


def test_youtube_signal_sums_only_matching_videos():
    it = issue("c1", "10월 소비·생산·투자, 두달만에 트리플 감소")
    sig = np_.youtube_signal(it, VIDEOS, STATS)
    assert sig["views"] == 3263 + 3309 and sig["comments"] == 20
    assert {v["id"] for v in sig["videos"]} == {"v1", "v2"}
    assert sig["videos"][0]["url"].startswith("https://www.youtube.com/watch?v=")


def test_youtube_signal_is_none_without_match():
    assert np_.youtube_signal(issue("c2", "동국제강 사장 승진"), VIDEOS, STATS) is None


# ── 점수 ──────────────────────────────────────────────────────────────

def test_popularity_score_weights_outlets_rank_youtube():
    two = issue("c1", "제목")
    base = np_.popularity_score(two, rank=None, youtube=None)
    assert base == np_.WEIGHTS["outlets"] * 2 / np_.OUTLETS_CAP
    assert np_.popularity_score(two, rank=1, youtube=None) == base + np_.WEIGHTS["rank"]
    full = np_.popularity_score(two, rank=None, youtube={"views": 10 ** 6, "comments": 0})
    assert abs(full - (base + np_.WEIGHTS["youtube"])) < 1e-9
    assert np_.popularity_score(two, rank=None, youtube={"views": 0, "comments": 0}) == base


def test_apply_popularity_reorders_cuts_and_annotates():
    a, b, c = issue("c_a", "가"), issue("c_b", "나"), issue("c_c", "다")
    picked = {"경제": [a, b, c], "노후": []}
    signals = {"ranking": {"c_c": 1}, "youtube": {"c_b": {"views": 10 ** 5, "comments": 0, "videos": []}}}
    out = np_.apply_popularity(picked, signals, per_field=2)
    assert [i["cluster_id"] for i in out["경제"]] == ["c_b", "c_c"]
    assert out["경제"][0]["popularity"]["youtube"]["views"] == 10 ** 5
    assert out["경제"][1]["popularity"]["hankyung_rank"] == 1
    assert out["노후"] == []
    assert "popularity" not in a                      # 입력은 바꾸지 않는다


def test_apply_popularity_keeps_existing_order_when_no_signals():
    a, b = issue("c_a", "가", outlets=("연합뉴스", "경향신문")), issue("c_b", "나", outlets=("연합뉴스", "경향신문", "SBS"))
    out = np_.apply_popularity({"경제": [a, b]}, {"ranking": {}, "youtube": {}}, per_field=5)
    assert [i["cluster_id"] for i in out["경제"]] == ["c_a", "c_b"]   # 신호가 없으면 기존 순서(폴백)


# ── 할당량 ─────────────────────────────────────────────────────────────

def test_usage_ledger_resets_daily_and_blocks_over_cap(tmp_path):
    p = tmp_path / "usage.json"
    led = np_.UsageLedger(p, today="2026-11-30", cap=10)
    assert led.try_spend(6) and not led.try_spend(5) and led.try_spend(4)
    assert json.loads(p.read_text())["units"] == 10
    assert np_.UsageLedger(p, today="2026-12-01", cap=10).try_spend(10)


# ── 수집 (가짜 네트워크) ──────────────────────────────────────────────

def fake_youtube(pages):
    """playlistId별 페이지 목록을 돌려주는 가짜 GET. 호출 URL을 기록한다."""
    calls = []

    def get(url, timeout):
        calls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if "/playlistItems" in url:
            plist = pages.get(q["playlistId"])
            if plist is None:
                return 404, b""
            page = plist[int(q.get("pageToken", "0"))]
            return 200, json.dumps(page).encode()
        if "/videos" in url:
            items = [{"id": i, "statistics": {"viewCount": "100", "commentCount": "3"}} for i in q["id"].split(",")]
            return 200, json.dumps({"items": items}).encode()
        return 404, b""
    return get, calls


def item(vid, title, published):
    return {"snippet": {"title": title, "publishedAt": published, "resourceId": {"videoId": vid}}}


def test_fetch_channel_videos_stops_at_cutoff_and_isolates_failed_channel(tmp_path, caplog):
    pages = {"UU_ok": [{"items": [item("VVVVVVVVVV1", "새 영상", "2026-11-30T10:00:00Z"), item("VVVVVVVVVV2", "옛 영상", "2026-11-27T10:00:00Z")],
                        "nextPageToken": "1"},
                       {"items": [item("VVVVVVVVVV9", "더 옛 영상", "2026-11-26T10:00:00Z")]}]}
    get, calls = fake_youtube(pages)
    led = np_.UsageLedger(tmp_path / "u.json", today="2026-11-30", cap=100)
    with caplog.at_level(logging.WARNING):
        vids = np_.fetch_channel_videos(get, KEY, {"좋은채널": "UU_ok", "없는채널": "UU_missing"}, NOW, led, hours=48)
    assert [v["id"] for v in vids] == ["VVVVVVVVVV1"]
    assert sum("/playlistItems" in c for c in calls) == 2       # 컷오프 넘은 페이지에서 멈춤(UU_ok 1 + 실패 1)
    assert "없는채널" in caplog.text and KEY not in caplog.text


def test_collect_signals_skips_youtube_without_key_but_uses_ranking(tmp_path, caplog):
    def get(url, timeout):
        if url.endswith("/robots.txt"):
            return 404, b""
        if "hankyung.com/ranking" in url:
            return 200, RANKING_HTML.encode()
        raise AssertionError(f"예상 밖 요청 {url}")
    it = issue("c2", "코스피 6% 급등 마감")
    with caplog.at_level(logging.WARNING):
        sig = np_.collect_signals([it], NOW, get=get, api_key=None, usage_path=tmp_path / "u.json")
    assert sig["ranking"] == {"c2": 2} and sig["youtube"] == {}
    assert "YOUTUBE_API_KEY" in caplog.text


def test_collect_signals_skips_youtube_when_quota_exhausted(tmp_path):
    get, calls = fake_youtube({})
    usage = tmp_path / "u.json"
    usage.write_text(json.dumps({"date": "2026-11-30", "units": np_.DAILY_UNIT_CAP}), encoding="utf-8")

    def get_all(url, timeout):
        if "hankyung" in url:
            return 503, b""
        return get(url, timeout)
    sig = np_.collect_signals([issue("c1", "제목")], NOW, get=get_all, api_key=KEY, usage_path=usage, api_get=get_all)
    assert sig == {"ranking": {}, "youtube": {}}
    assert not any("googleapis" in c for c in calls)


def test_collect_signals_never_raises_and_never_logs_key(tmp_path, caplog):
    def boom(url, timeout):
        raise OSError(f"연결 실패 {url}")
    with caplog.at_level(logging.WARNING):
        sig = np_.collect_signals([issue("c1", "제목")], NOW, get=boom, api_key=KEY, usage_path=tmp_path / "u.json", api_get=boom)
    assert sig == {"ranking": {}, "youtube": {}}
    assert KEY not in caplog.text


def test_extra_videos_need_stronger_match_than_the_best_one():
    """가장 비슷한 영상은 0.20이면 충분하지만, 추가 영상은 0.40 이상만 더한다(실측: 0.26 다른 사건 영상이 붙었다)."""
    it = issue("c1", "증권사 이어 한국거래소·금투협도 뚫렸다…자본시장 전산망 보안 비상")
    vids = [{"channel": "연합뉴스TV", "id": "a", "title": "한국거래소·금투협 해킹…자본시장 전산망 보안 비상"},     # 유사도 0.57
            {"channel": "MBCNEWS", "id": "b", "title": "인터넷우체국도 뚫렸다…전산망 보안 비상"}]                # 0.26, 다른 사건
    sig = np_.youtube_signal(it, vids, {"a": {"views": 205, "comments": 0}, "b": {"views": 25755, "comments": 0}})
    assert [v["id"] for v in sig["videos"]] == ["a"]


# ── Phase 4A 보강 (Phase 2 리뷰 이월) ─────────────────────────────────

def test_hankyung_parser_does_not_shift_rank_to_next_item():
    html = """<li><em class="rank txt-num">1</em><h2><a class="t" data-x="1" href="https://www.hankyung.com/article/aaa111">
    <span>첫째 기사</span></a></h2></li>
    <li><em class="rank txt-num">2</em><h2><a href="https://www.hankyung.com/article/bbb222?utm=x#c">둘째 기사</a></h2></li>"""
    ranking = np_.parse_hankyung_ranking(html)
    assert (2, "https://www.hankyung.com/article/bbb222", "둘째 기사") in ranking
    assert all(not (r == 1 and "bbb222" in u) for r, u, _ in ranking)      # 1위가 둘째 기사에 붙지 않는다


def test_hankyung_parser_is_linear_on_hostile_input():
    import time
    start = time.monotonic()
    np_.parse_hankyung_ranking('<em class="rank">1</em>' * 100_000)
    assert time.monotonic() - start < 2


def test_negative_or_bad_stats_never_break_scoring(tmp_path):
    it = issue("c1", "10월 소비·생산·투자, 두달만에 트리플 감소")
    vids = [{"channel": "SBS 뉴스", "id": "AAAAAAAAAAA", "title": "10월 소비·생산·투자 트리플 감소…소매판매 최대 폭"}]
    sig = np_.youtube_signal(it, vids, {"AAAAAAAAAAA": {"views": -5, "comments": -1}})
    assert np_.popularity_score(it, rank=None, youtube=sig) >= 0
    np_.apply_popularity({"경제": [it]}, {"ranking": {}, "youtube": {"c1": {"views": -9, "comments": -9}}}, per_field=5)


def test_fetch_video_stats_isolates_bad_items(tmp_path):
    def get(url, timeout):
        items = [{"statistics": {"viewCount": "5"}},                                   # id 없음
                 {"id": "BBBBBBBBBBB", "statistics": {"viewCount": "abc"}},             # 숫자 아님
                 {"id": "CCCCCCCCCCC", "statistics": {"viewCount": "-3", "commentCount": "2"}},
                 {"id": "DDDDDDDDDDD", "statistics": {"viewCount": "100", "commentCount": "4"}}]
        return 200, json.dumps({"items": items}).encode()
    led = np_.UsageLedger(tmp_path / "u.json", today="2026-11-30", cap=10)
    stats = np_.fetch_video_stats(get, KEY, ["BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD"], led)
    assert stats["DDDDDDDDDDD"] == {"views": 100, "comments": 4}
    assert stats["CCCCCCCCCCC"]["views"] == 0 and "BBBBBBBBBBB" not in stats


def test_usage_ledger_negative_units_do_not_grant_unlimited_budget(tmp_path):
    p = tmp_path / "u.json"
    p.write_text(json.dumps({"date": "2026-11-30", "units": -99999}), encoding="utf-8")
    led = np_.UsageLedger(p, today="2026-11-30", cap=10)
    assert led.try_spend(10) and not led.try_spend(1)


def test_redact_also_hides_url_encoded_key():
    key = "abc+def/ghi="
    from urllib.parse import quote
    assert key not in np_.redact(f"x {key} y", key) and quote(key, safe="") not in np_.redact(f"x {quote(key, safe='')} y", key)


def test_invalid_video_ids_are_dropped(tmp_path):
    pages = {"UU_ok": [{"items": [item("bad id!", "트리플 감소 영상", "2026-11-30T10:00:00Z"),
                                  item("EEEEEEEEEEE", "정상 영상", "2026-11-30T10:00:00Z")]}]}
    get, _ = fake_youtube(pages)
    led = np_.UsageLedger(tmp_path / "u.json", today="2026-11-30", cap=100)
    vids = np_.fetch_channel_videos(get, KEY, {"채널": "UU_ok"}, NOW, led, hours=48)
    assert [v["id"] for v in vids] == ["EEEEEEEEEEE"]


def test_api_requests_do_not_follow_redirects():
    import urllib.error
    import pytest
    with pytest.raises(urllib.error.URLError):
        np_._NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://evil.example/?key=x")


def test_one_bad_issue_does_not_drop_all_signals(tmp_path):
    def get(url, timeout):
        if url.endswith("/robots.txt"):
            return 404, b""
        return 200, RANKING_HTML.encode()
    good, bad = issue("c2", "코스피 6% 급등 마감"), {"cluster_id": "c_bad", "titles": [], "outlets": [], "sources": []}
    sig = np_.collect_signals([bad, good], NOW, get=get, api_key=None, usage_path=tmp_path / "u.json")
    assert sig["ranking"] == {"c2": 2}


# ── Phase 4A 리뷰 반영 ─────────────────────────────────────────────────

def test_injected_get_is_never_used_for_youtube_api(tmp_path, monkeypatch):
    """한경용 get을 넘겨도 키가 실린 API 호출은 리다이렉트 없는 api_http_get으로만 나간다."""
    seen = []
    monkeypatch.setattr(np_, "api_http_get", lambda url, timeout=None: seen.append(url) or (200, b'{"items": []}'))
    monkeypatch.setattr(np_.time, "sleep", lambda s: None)
    page_get_calls = []

    def page_get(url, timeout=None):
        page_get_calls.append(url)
        return 200, b""
    np_.collect_signals([issue("c1", "제목")], NOW, get=page_get, api_key=KEY, usage_path=tmp_path / "u.json")
    assert seen and all(u.startswith(np_.YOUTUBE_API) for u in seen)
    assert not any(u.startswith(np_.YOUTUBE_API) for u in page_get_calls)


def test_hankyung_title_with_gt_in_attribute():
    html = ('<em class="rank">5</em><a href="https://www.hankyung.com/article/2026113012345" '
            'title="a>b">다섯 번째 기사</a>')
    assert np_.parse_hankyung_ranking(html) == [(5, "https://www.hankyung.com/article/2026113012345", "다섯 번째 기사")]


def test_hankyung_unquoted_apostrophe_attribute_is_not_dropped():
    html = ('<em class="rank1">1</em><a href="https://www.hankyung.com/article/2026113000009" title=it\'s>제목</a>')
    assert np_.parse_hankyung_ranking(html) == [(1, "https://www.hankyung.com/article/2026113000009", "제목")]
