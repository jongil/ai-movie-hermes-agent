"""다이제스트 선별 테스트: 사건 묶음 → 점수 → 기출·최근 발송 제외 → 상위 N."""
import news_select as ns

NOW = "2026-11-29T00:00:00+00:00"


def art(aid, title, source, cluster, published="2026-11-28T22:00:00+00:00", snippet="요약", url=None):
    return {"id": aid, "title": title, "source_name": source, "cluster_id": cluster,
            "published": published, "fetched_at": published, "snippet": snippet,
            "url": url or f"https://{source}.example/{aid}"}


PENSION = [art("p1", "국민연금 적립금 석달만에 202조원 감소", "연합뉴스", "c_p"),
           art("p2", "국민연금, 석달 새 적립금 202조 줄어", "경향신문", "c_p"),
           art("p3", "국민연금 적립금… 석달새 202조 줄어", "동아일보", "c_p")]
WEATHER = [art(f"w{i}", f"{r} 풍랑주의보 해제", "연합뉴스", "c_w") for i, r in enumerate(["남해", "제주", "경북"])]
STEEL = [art("s1", "동국제강 장선익 사장 승진", "조선일보", "c_s"),
         art("s2", "동국제강 오너 4세 장선익 사장 승진", "동아일보", "c_s")]


def test_build_issues_groups_by_cluster_and_counts_distinct_outlets():
    issues = {i["cluster_id"]: i for i in ns.build_issues(PENSION + WEATHER, NOW, hours=24)}
    assert issues["c_p"]["outlets"] == ["경향신문", "동아일보", "연합뉴스"]
    assert issues["c_w"]["outlets"] == ["연합뉴스"]
    assert len(issues["c_p"]["sources"]) == 3          # 언론사별 대표 링크 1개


def test_build_issues_ignores_articles_outside_window():
    old = [art("o1", "옛 기사", "연합뉴스", "c_o", published="2026-11-27T00:00:00+00:00")]
    assert ns.build_issues(old, NOW, hours=24) == []


def test_score_prefers_outlet_count_over_cluster_size():
    issues = {i["cluster_id"]: i for i in ns.build_issues(PENSION + WEATHER, NOW, hours=24)}
    assert ns.score(issues["c_p"], NOW) > ns.score(issues["c_w"], NOW)


def test_field_keywords_raise_score():
    a = ns.build_issues(STEEL, NOW, hours=24)[0]
    b = ns.build_issues([art("x1", "동국제강 장선익 사장 승진…금리 부담", "조선일보", "c_x"),
                         art("x2", "동국제강 장선익 사장 승진", "동아일보", "c_x")], NOW, hours=24)[0]
    assert ns.score(b, NOW) > ns.score(a, NOW)


def test_select_requires_two_outlets_and_excludes_covered_and_recently_sent():
    covered = ["국민연금 적립금 202조 감소의 의미"]
    picked = ns.select(PENSION + WEATHER + STEEL, NOW, covered_titles=covered, sent_cluster_ids=set(), top_n=5)
    assert [i["cluster_id"] for i in picked] == ["c_s"]
    picked2 = ns.select(PENSION + STEEL, NOW, covered_titles=[], sent_cluster_ids={"c_s"}, top_n=5)
    assert [i["cluster_id"] for i in picked2] == ["c_p"]


def test_select_respects_top_n_and_order():
    picked = ns.select(PENSION + STEEL, NOW, covered_titles=[], sent_cluster_ids=set(), top_n=1)
    assert [i["cluster_id"] for i in picked] == ["c_p"]


def test_recent_sent_cluster_ids_reads_digest_history(tmp_path):
    p = tmp_path / "digests.jsonl"
    p.write_text('{"sent_at": "2026-11-28T12:00:00+00:00", "items": [{"cluster_id": "c1"}]}\n'
                 '{"sent_at": "2026-11-20T12:00:00+00:00", "items": [{"cluster_id": "c_old"}]}\n'
                 'broken\n', encoding="utf-8")
    assert ns.recent_sent_cluster_ids(p, NOW, days=3) == {"c1"}


def test_covered_titles_reads_corpus_and_queue(tmp_path):
    corpus = tmp_path / "index.jsonl"
    corpus.write_text('{"title": "전세사기 피해 구제"}\n', encoding="utf-8")
    queue = tmp_path / "queue.jsonl"
    queue.write_text('{"topic": "환율 급등", "status": "done"}\n{"topic": null, "status": "error"}\n', encoding="utf-8")
    assert ns.covered_titles(corpus, queue) == ["전세사기 피해 구제", "환율 급등"]


def test_recent_sent_uses_final_status_per_digest(tmp_path):
    p = tmp_path / "digests.jsonl"
    rows = [{"digest_id": "d1", "status": "pending", "sent_at": "2026-11-28T12:00:00+00:00", "items": [{"cluster_id": "c1"}]},
            {"digest_id": "d1", "status": "sent"},
            {"digest_id": "d2", "status": "pending", "sent_at": "2026-11-28T13:00:00+00:00", "items": [{"cluster_id": "c2"}]},
            {"digest_id": "d2", "status": "failed"},
            {"digest_id": "d3", "status": "pending", "sent_at": "2026-11-28T14:00:00+00:00", "items": [{"cluster_id": "c3"}]}]
    import json as _json
    p.write_text("".join(_json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert ns.recent_sent_cluster_ids(p, NOW, days=3) == {"c1", "c3"}


def test_build_issues_skips_malformed_articles():
    bad = [{"id": "b1", "title": "제목", "url": "https://x/1", "published": "2026-11-28T22:00:00+00:00",
            "fetched_at": "2026-11-28T22:00:00+00:00"},                      # cluster_id·source_name 없음
           {**art("b2", "제목2", "연합뉴스", "c_b"), "source_name": None}]
    issues = ns.build_issues(PENSION + bad, NOW, hours=24)
    assert [i["cluster_id"] for i in issues] == ["c_p"]


def test_build_issues_skips_articles_with_bad_timestamps():
    bad = [{**art("t1", "제목", "연합뉴스", "c_t"), "published": "2026-11-28T22:00:00"},          # 시간대 없음
           {**art("t2", "제목", "경향신문", "c_t"), "published": None, "fetched_at": None},          # 시각 없음
           {**art("t3", "제목", "동아일보", "c_t"), "published": "어제"}]                           # 형식 불량
    issues = ns.build_issues(PENSION + bad, NOW, hours=24)
    assert [i["cluster_id"] for i in issues] == ["c_p"]


def test_select_accepts_raw_list_with_bad_records():
    raw = PENSION + STEEL + [{"title": "x"}, {**art("t1", "y", "연합뉴스", "c_y"), "fetched_at": "2026-11-28T22:00:00",
                                              "published": None}]
    picked = ns.select(raw, NOW, covered_titles=[], sent_cluster_ids=set(), top_n=5)
    assert [i["cluster_id"] for i in picked] == ["c_p", "c_s"]
