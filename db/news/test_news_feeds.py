"""RSS/Atom 파싱·정규화 테스트 (네트워크 없음, 고정 XML fixture)."""
import unicodedata

import pytest

from news_feeds import (
    SNIPPET_MAX, FeedError, canonical_url, clean_text, parse_date, parse_feed,
)

SRC = {"id": "donga_economy", "name": "동아일보"}
FETCHED = "2026-11-29T00:00:00+00:00"

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item><title>\xea\xb5\xad\xeb\xaf\xbc\xec\x97\xb0\xea\xb8\x88 &amp; \xec\xa0\x81\xeb\xa6\xbd\xea\xb8\x88</title>
<link>https://www.donga.com/news/1?utm_source=rss</link>
<description><![CDATA[<p>\xec\x84\x9d\xeb\x8b\xac \xec\x83\x88 <b>202\xec\xa1\xb0</b></p>]]></description>
<pubDate>Sun, 29 Nov 2026 09:00:00 +0900</pubDate></item>
<item><title>\xeb\xa7\x81\xed\x81\xac \xec\x97\x86\xec\x9d\x8c</title><description>x</description></item>
<item><title>  </title><link>https://www.donga.com/news/3</link></item>
</channel></rss>"""

RSS_DC = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
<item><title>A</title><link>https://www.khan.co.kr/article/1</link>
<dc:date>2026-11-28T15:18:00+09:00</dc:date></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>B</title><link href="https://example.com/b"/><updated>2026-11-28T00:00:00Z</updated>
<summary>sum</summary></entry>
</feed>"""


def test_canonical_url_drops_tracking_fragment_and_lowercases_host():
    url = "https://WWW.Khan.co.kr/article/1/?utm_source=khan_rss&id=3&fbclid=z#top"
    assert canonical_url(url) == "https://www.khan.co.kr/article/1/?id=3"


def test_canonical_url_without_query_is_stable():
    assert canonical_url("https://www.yna.co.kr/view/AKR1") == "https://www.yna.co.kr/view/AKR1"


def test_clean_text_strips_tags_unescapes_entities_and_nfc():
    nfd = unicodedata.normalize("NFD", "삼성SDI")
    out = clean_text(f"<p>SK온 443&#13247;,  {nfd}</p>")
    assert out == "SK온 443㎿, 삼성SDI"
    assert unicodedata.is_normalized("NFC", out)


def test_parse_date_rfc2822_to_utc_iso():
    assert parse_date("Sun, 29 Nov 2026 09:00:00 +0900") == "2026-11-29T00:00:00+00:00"


def test_parse_date_rfc2822_with_colon_offset_keeps_timezone():
    # 매경 RSS 실측 표기(2026-11-29): 비표준 '+09:00'. tz를 잃으면 9시간 미래 시각이 된다.
    assert parse_date("Sun, 29 Nov 2026 09:26:53 +09:00") == "2026-11-29T00:26:53+00:00"
    assert parse_date("29 Nov 2026 09:26:53 +09:00") == "2026-11-29T00:26:53+00:00"


def test_parse_date_iso_with_offset_to_utc():
    assert parse_date("2026-11-28T15:18:00+09:00") == "2026-11-28T06:18:00+00:00"


@pytest.mark.parametrize("raw", [None, "", "not a date"])
def test_parse_date_missing_or_garbage_is_none(raw):
    assert parse_date(raw) is None


def test_parse_feed_rss_skips_items_without_link_or_title():
    arts = parse_feed(RSS, SRC, FETCHED)
    assert len(arts) == 1
    a = arts[0]
    assert a["title"] == "국민연금 & 적립금"
    assert a["url"] == "https://www.donga.com/news/1"
    assert a["snippet"] == "석달 새 202조"
    assert a["published"] == "2026-11-29T00:00:00+00:00"
    assert a["source_id"] == "donga_economy"
    assert a["source_name"] == "동아일보"
    assert a["fetched_at"] == FETCHED


def test_parse_feed_reads_dc_date_namespace():
    (a,) = parse_feed(RSS_DC, {"id": "khan", "name": "경향신문"}, FETCHED)
    assert a["published"] == "2026-11-28T06:18:00+00:00"
    assert a["snippet"] == ""


def test_parse_feed_atom_entry():
    (a,) = parse_feed(ATOM, {"id": "ex", "name": "Ex"}, FETCHED)
    assert (a["title"], a["url"], a["snippet"]) == ("B", "https://example.com/b", "sum")
    assert a["published"] == "2026-11-28T00:00:00+00:00"


def test_parse_feed_truncates_long_snippet():
    long = ("가" * (SNIPPET_MAX + 50)).encode()
    xml = (b"<rss><channel><item><title>T</title><link>https://e.com/1</link><description>"
           + long + b"</description></item></channel></rss>")
    (a,) = parse_feed(xml, SRC, FETCHED)
    assert len(a["snippet"]) == SNIPPET_MAX


def test_parse_feed_invalid_xml_raises_feed_error():
    with pytest.raises(FeedError):
        parse_feed(b"<html><body>404</body>", SRC, FETCHED)


# ---- 리뷰 반영 (2026-11-29 REQUEST_CHANGES) ----

RSS1 = b"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
<item><title>R1</title><link>https://e.com/r1</link><description>d1</description>
<dc:date>2026-11-28T10:00:00+09:00</dc:date></item>
</rdf:RDF>"""

ATOM_SELF_FIRST = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>S</title>
<link rel="self" href="https://e.com/self"/><link rel="alternate" href="https://e.com/article"/>
</entry></feed>"""


def test_parse_feed_rss1_rdf_namespaced_items():
    (a,) = parse_feed(RSS1, SRC, FETCHED)
    assert (a["title"], a["url"], a["snippet"]) == ("R1", "https://e.com/r1", "d1")
    assert a["published"] == "2026-11-28T01:00:00+00:00"


def test_parse_feed_atom_prefers_alternate_link_over_self():
    (a,) = parse_feed(ATOM_SELF_FIRST, SRC, FETCHED)
    assert a["url"] == "https://e.com/article"


def test_parse_feed_skips_item_with_malformed_link_but_keeps_others():
    xml = (b"<rss><channel><item><title>bad</title><link>http://[bad/x</link></item>"
           b"<item><title>good</title><link>https://e.com/ok</link></item></channel></rss>")
    assert [a["title"] for a in parse_feed(xml, SRC, FETCHED)] == ["good"]


def test_parse_date_without_timezone_is_treated_as_kst():
    assert parse_date("2026-11-29") == "2026-11-28T15:00:00+00:00"
    assert parse_date("Sun, 29 Nov 2026 10:00:00 KST") == "2026-11-29T01:00:00+00:00"


def test_parse_date_out_of_range_is_none_not_overflow():
    # 0001년 +09:00은 UTC로 바꾸면 0년 → OverflowError. 소스 전체가 아니라 날짜만 버린다.
    # (RFC 2822 '0001'은 email.utils가 2001년으로 해석하므로 ISO만 검사한다)
    assert parse_date("0001-01-01T00:00:00+09:00") is None
