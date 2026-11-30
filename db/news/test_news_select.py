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


# ── 분야별 선별 (계획 20261130-1117 Phase 1) ──────────────────────────────

def issue_of(*titles, outlets=("연합뉴스", "경향신문"), cluster="c_t", published="2026-11-28T22:00:00+00:00"):
    """제목 목록을 언론사들에 나눠 담은 이슈 하나."""
    arts = [art(f"{cluster}_{k}", t, outlets[k % len(outlets)], cluster, published=published)
            for k, t in enumerate(titles)]
    return ns.build_issues(arts, NOW, hours=72)[0]


def test_primary_field_picks_field_with_most_hits():
    assert ns.primary_field(issue_of("국민연금 개편안…고령층 금리 영향은")) == "노후"   # 노후 2(국민연금·고령) > 경제 1


def test_primary_field_breaks_ties_by_fixed_field_order():
    assert ns.primary_field(issue_of("금리 인상에 집값 흔들")) == "경제"          # 경제 1 = 부동산 1 → 앞 순서


def test_primary_field_is_none_without_keywords():
    assert ns.primary_field(issue_of("동국제강 장선익 사장 승진")) is None


def test_aging_infrastructure_is_not_retirement():
    """'노후(老朽)' 시설·건물 기사는 노후(老後) 분야로 세지 않는다(실측 오매칭)."""
    assert ns.primary_field(issue_of("진주시, 상평산단 재생사업 준공…노후 산단 체질 개선")) is None
    assert ns.primary_field(issue_of("오사카 글리코 간판 노후로 교체")) is None
    assert ns.primary_field(issue_of("노후화된 교량 긴급 점검")) is None
    assert ns.primary_field(issue_of("노후 아파트 재건축 속도")) == "부동산"


def test_retirement_keywords_cover_pension_and_elderly_topics():
    for title in ("퇴직연금 IRP 수익률 비교", "정년 연장 논의 본격화", "치매 노인 돌봄 공백", "기초연금 인상"):
        assert ns.primary_field(issue_of(title)) == "노후", title


def test_aging_infrastructure_does_not_raise_score():
    plain = issue_of("상평산단 재생사업 준공…산단 체질 개선", cluster="c_a")
    aging = issue_of("상평산단 재생사업 준공…노후 산단 체질 개선", cluster="c_b")
    assert ns.score(aging, NOW) == ns.score(plain, NOW)


def _two_outlet(cluster, title, published="2026-11-28T22:00:00+00:00"):
    return [art(f"{cluster}1", title, "연합뉴스", cluster, published=published),
            art(f"{cluster}2", title, "경향신문", cluster, published=published)]


def test_select_by_field_returns_every_field_in_order_and_caps_each():
    arts = [a for k in range(7) for a in _two_outlet(f"c_e{k}", f"코스피 {k}차 급등 기업{k}")]
    picked = ns.select_by_field(arts, NOW, covered_titles=[], sent_cluster_ids=set(), per_field=5)
    assert list(picked) == list(ns.FIELD_KEYWORDS)
    assert len(picked["경제"]) == 5
    assert picked["부동산"] == [] and picked["노후"] == []
    assert all(i["field"] == "경제" for i in picked["경제"])


def test_select_by_field_puts_each_issue_in_one_field_only():
    arts = _two_outlet("c_m", "금리 인상에 집값 흔들")
    picked = ns.select_by_field(arts, NOW, covered_titles=[], sent_cluster_ids=set())
    hits = [f for f, items in picked.items() for i in items if i["cluster_id"] == "c_m"]
    assert hits == ["경제"]


def test_select_by_field_retirement_allows_single_outlet_within_48h():
    nohu_old = [art("n1", "국민연금 개혁안 공개", "연합뉴스", "c_n", published="2026-11-27T18:00:00+00:00")]   # 30시간 전, 1곳
    econ_single = [art("e1", "코스피 급등", "연합뉴스", "c_e")]                                              # 1곳
    econ_old = _two_outlet("c_o", "환율 급락", published="2026-11-27T18:00:00+00:00")                       # 30시간 전, 2곳
    picked = ns.select_by_field(nohu_old + econ_single + econ_old, NOW, covered_titles=[], sent_cluster_ids=set())
    assert [i["cluster_id"] for i in picked["노후"]] == ["c_n"]
    assert picked["경제"] == []


def test_select_by_field_excludes_sent_and_covered_and_caps_sources():
    arts = (_two_outlet("c_s", "코스피 급등") + _two_outlet("c_c", "환율 급락")
            + [art(f"c_p{k}", "금리 동결 결정", src, "c_p") for k, src in enumerate(["연합뉴스", "경향신문", "동아일보", "SBS"])])
    picked = ns.select_by_field(arts, NOW, covered_titles=["환율 급락의 배경"], sent_cluster_ids={"c_s"})
    assert [i["cluster_id"] for i in picked["경제"]] == ["c_p"]
    assert len(picked["경제"][0]["sources"]) == ns.MAX_SOURCES_PER_ISSUE


def test_select_by_field_never_puts_one_cluster_in_two_fields_across_windows():
    """48시간 창에서만 보이는 옛 기사 때문에 대표 분야가 달라져도 사건은 한 분야에만 들어간다(리뷰 재현)."""
    arts = [art("d1", "금리 인상 환율", "연합뉴스", "c_d", published="2026-11-28T22:00:00+00:00"),
            art("d2", "금리 환율", "경향신문", "c_d", published="2026-11-28T21:00:00+00:00"),
            art("d3", "연금 퇴직 노인 정년", "동아일보", "c_d", published="2026-11-27T18:00:00+00:00")]
    picked = ns.select_by_field(arts, NOW, covered_titles=[], sent_cluster_ids=set())
    hits = [f for f, items in picked.items() for i in items if i["cluster_id"] == "c_d"]
    assert len(hits) == 1


def test_retirement_phrases_are_not_mistaken_for_aging_infrastructure():
    assert ns.primary_field(issue_of("노후 주택연금 가입 늘었다")) == "노후"
    assert ns.primary_field(issue_of("노후 공공 일자리 확대")) == "노후"
    assert ns.primary_field(issue_of("노후 주거복지 강화")) == "노후"


def test_pension_compound_word_is_not_triple_counted():
    issue = issue_of("퇴직연금 수수료 인하")
    assert ns._field_hits(issue)["노후"] == 2            # 연금 + 퇴직 (퇴직연금을 따로 또 세지 않음)



# ── Phase 4A 보강 (Phase 1 리뷰 이월) ─────────────────────────────────

def test_keyword_contained_in_another_hit_is_counted_once():
    """국민연금·기초연금은 연금과 겹친다 → 더 긴 키워드 하나로만 센다."""
    assert ns._field_hits(issue_of("국민연금 개편"))["노후"] == 1
    assert ns._field_hits(issue_of("기초연금 인상"))["노후"] == 1


def test_more_aging_infrastructure_phrases_are_excluded():
    for title in ("노후한 시설 정비", "노후된 아파트 단지", "노후 학교 리모델링", "노후 석탄발전소 폐쇄",
                  "노후 항만 교체", "노후 공공임대 개선", "노후 도시 재생"):
        assert ns._field_hits(issue_of(title))["노후"] == 0, title


def test_inheritance_tax_news_is_not_retirement():
    """'상속'은 가업상속공제·세수 기사를 노후로 끌어와 노후 키워드에서 뺐다(실측 오분류)."""
    assert ns.primary_field(issue_of("부득이한 비거주 인정 확대…병원도 가업상속공제 대상")) != "노후"
    assert ns.primary_field(issue_of("국세 수입 432조…상속·증여세도 늘어")) != "노후"


def test_select_by_field_negative_per_field_returns_empty_lists():
    arts = [a for k in range(3) for a in _two_outlet(f"c_n{k}", f"코스피 {k}차 급등")]
    picked = ns.select_by_field(arts, NOW, covered_titles=[], sent_cluster_ids=set(), per_field=-1)
    assert all(v == [] for v in picked.values())



def test_aging_exclusion_does_not_eat_lunchbox_gas_or_school_life():
    ex = ns.FIELD_EXCLUDES["노후"]
    for t in ("노후 도시락 배달", "노후 도시가스 요금 부담", "노후 학교생활 대비 연금"):
        assert "노후" in ex.sub(" ", t), t
    assert "노후" not in ex.sub(" ", "노후 도시 재정비")
