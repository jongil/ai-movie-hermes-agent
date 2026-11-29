"""같은 사건 묶기 테스트. 쌍 예시는 2026-11-29 실제 RSS 제목(Phase 1 보정)."""
import copy

from news_cluster import SIMILARITY_MIN, assign_clusters, similarity, title_key


def art(aid, title, published="2026-11-29T00:00:00+00:00", cluster_id=None):
    rec = {"id": aid, "title": title, "published": published, "fetched_at": published}
    if cluster_id:
        rec["cluster_id"] = cluster_id
    return rec


def test_title_key_drops_brackets_punctuation_and_spaces():
    assert title_key("[속보] 국민연금, 석달 새 적립금 202조 줄어(종합)") == "국민연금석달새적립금202조줄어"


def test_same_event_from_two_outlets_is_similar():
    a = "국민연금 적립금… 석달새 202조 줄어"
    b = "국민연금, 석달 새 적립금 202조 줄어"
    assert similarity(a, b) >= SIMILARITY_MIN


def test_same_event_reworded_numbers_still_clusters():
    a = "인터넷우체국도 털렸다…하루치만 11.3만명 개인정보 유출"
    b = "인터넷우체국 개인정보 유출…하루치만 11만 3천여 명"
    assert similarity(a, b) >= SIMILARITY_MIN


def test_different_events_are_not_similar():
    assert similarity("동국제강 장선익 사장 승진", "국민연금, 석달 새 적립금 202조 줄어") < SIMILARITY_MIN


def test_assign_clusters_single_linkage_chains_members():
    recs = [
        art("a", "GS, 동해에 15조 투입해 1.2GW AI데이터센터 착공"),
        art("b", "1.2GW급 GS 동해 AI 데이터센터 착공…아시아 최대 규모 첫 삽"),
        art("c", "해뜨는 ‘동해’가 AI 거점으로... GS, 아시아 최대 데이터센터 첫 삽"),
        art("d", "동국제강 장선익 사장 승진"),
    ]
    out = assign_clusters(recs)
    ids = {r["id"]: r["cluster_id"] for r in out}
    assert ids["a"] == ids["b"] == ids["c"]
    assert ids["d"] != ids["a"]


def test_assign_clusters_respects_time_window():
    recs = [
        art("a", "코스피 4% 코스닥 8% 급등", "2026-11-20T00:00:00+00:00"),
        art("b", "코스피 4% 코스닥 8% 급등", "2026-11-25T00:00:00+00:00"),
    ]
    out = assign_clusters(recs)
    assert out[0]["cluster_id"] != out[1]["cluster_id"]


def test_assign_clusters_keeps_existing_ids_and_does_not_mutate_input():
    recs = [art("a", "국민연금 적립금… 석달새 202조 줄어", cluster_id="c_old"),
            art("b", "국민연금, 석달 새 적립금 202조 줄어")]
    before = copy.deepcopy(recs)
    out = assign_clusters(recs)
    assert recs == before
    assert out[0]["cluster_id"] == "c_old"
    assert out[1]["cluster_id"] == "c_old"


def test_assign_clusters_uses_fetched_at_when_published_missing():
    a = art("a", "국민연금 적립금… 석달새 202조 줄어")
    b = {"id": "b", "title": "국민연금, 석달 새 적립금 202조 줄어", "published": None,
         "fetched_at": "2026-11-29T01:00:00+00:00"}
    out = assign_clusters([a, b])
    assert out[0]["cluster_id"] == out[1]["cluster_id"]


def test_existing_clusters_are_not_recompared_with_each_other():
    # 이미 다른 묶음으로 확정된 기존 기사끼리는 다시 비교하지 않는다(증분). 묶음이 매 실행 흔들리지 않게.
    recs = [art("a", "국민연금 적립금… 석달새 202조 줄어", cluster_id="c1"),
            art("b", "국민연금, 석달 새 적립금 202조 줄어", cluster_id="c2")]
    out = assign_clusters(recs)
    assert [r["cluster_id"] for r in out] == ["c1", "c2"]


def test_new_article_bridging_two_existing_clusters_merges_them():
    recs = [art("a", "GS, 동해에 15조 투입해 1.2GW AI데이터센터 착공", cluster_id="c1"),
            art("c", "해뜨는 ‘동해’가 AI 거점으로... GS, 아시아 최대 데이터센터 첫 삽", cluster_id="c2"),
            art("b", "1.2GW급 GS 동해 AI 데이터센터 착공…아시아 최대 규모 첫 삽")]
    out = assign_clusters(recs)
    assert {r["cluster_id"] for r in out} == {"c1"}


def test_incremental_clustering_is_fast_with_many_existing_records():
    import time
    old = [art(f"o{i}", f"기존 기사 제목 {i} 번 고유어{i * 7919}", cluster_id=f"c{i}") for i in range(6000)]
    new = [art(f"n{i}", f"새 기사 {i} 다른말{i * 104729}") for i in range(50)]
    t0 = time.perf_counter()
    out = assign_clusters(old + new)
    assert time.perf_counter() - t0 < 3.0          # 전체 O(n^2)이면 6,000건에 15초 이상
    assert len(out) == 6050
