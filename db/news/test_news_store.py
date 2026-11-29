"""기사 저장소(jsonl) 테스트: 라운드트립·URL 중복 제거·보존 기간."""
import unicodedata

from news_store import load, merge, prune, save_all


def rec(url, fetched="2026-11-29T00:00:00+00:00", title="제목"):
    return {"url": url, "title": title, "fetched_at": fetched}


def test_load_missing_file_is_empty(tmp_path):
    assert load(tmp_path / "none.jsonl") == []


def test_save_and_load_round_trip_keeps_korean_and_nfc(tmp_path):
    p = tmp_path / "a.jsonl"
    save_all([rec("https://e.com/1", title=unicodedata.normalize("NFD", "환율"))], p)
    assert "환율" in p.read_text(encoding="utf-8")
    (r,) = load(p)
    assert unicodedata.is_normalized("NFC", r["title"])


def test_save_all_leaves_no_temp_file(tmp_path):
    p = tmp_path / "a.jsonl"
    save_all([rec("https://e.com/1")], p)
    assert sorted(x.name for x in tmp_path.iterdir()) == ["a.jsonl"]


def test_merge_dedupes_by_url_and_keeps_existing_first():
    existing = [rec("https://e.com/1")]
    merged, added = merge(existing, [rec("https://e.com/1"), rec("https://e.com/2"), rec("https://e.com/2")])
    assert [r["url"] for r in merged] == ["https://e.com/1", "https://e.com/2"]
    assert [r["url"] for r in added] == ["https://e.com/2"]
    assert existing == [rec("https://e.com/1")]


def test_prune_drops_records_older_than_retention():
    recs = [rec("https://e.com/old", "2026-11-14T23:59:59+00:00"),
            rec("https://e.com/new", "2026-11-15T00:00:01+00:00")]
    out = prune(recs, now="2026-11-29T00:00:00+00:00", days=14)
    assert [r["url"] for r in out] == ["https://e.com/new"]


def test_load_skips_corrupt_line_instead_of_failing(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_text('{"url": "https://e.com/1", "title": "a", "fetched_at": "2026-11-29T00:00:00+00:00"}\n'
                 '{"url": "https://e.c\n', encoding="utf-8")
    assert [r["url"] for r in load(p)] == ["https://e.com/1"]


def test_load_skips_wrong_shape_lines_and_invalid_utf8(tmp_path):
    good = '{"url": "https://e.com/1", "title": "a", "fetched_at": "2026-11-29T00:00:00+00:00"}'
    bad_lines = ["123", "null", "[1]", '{"a": 1}', '{"url": "https://e.com/2", "title": "b", "fetched_at": "x"}',
                 '{"url": 5, "title": "c", "fetched_at": "2026-11-29T00:00:00+00:00"}']
    p = tmp_path / "a.jsonl"
    p.write_bytes(("\n".join(bad_lines) + "\n").encode() + b"\xff\xfe broken\n" + good.encode() + b"\n")
    assert [r["url"] for r in load(p)] == ["https://e.com/1"]


def test_load_clears_unparseable_published():
    import json as _json
    import tempfile
    from pathlib import Path
    d = Path(tempfile.mkdtemp())
    p = d / "a.jsonl"
    p.write_text(_json.dumps({"url": "https://e.com/1", "title": "a", "published": "garbage",
                              "fetched_at": "2026-11-29T00:00:00+00:00"}) + "\n", encoding="utf-8")
    assert load(p)[0]["published"] is None
