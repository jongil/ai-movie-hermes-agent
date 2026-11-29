"""같은 사건을 다룬 기사 묶기 (제목 문자 bigram Jaccard, 단일 연결, 시간 창, 증분).

임계값 0.20은 2026-11-29 실제 RSS 9개 소스 제목 399건으로 보정했다: 0.20 이상 쌍은
거의 전부 같은 사건(국민연금 202조, 동국제강 인사, GS 데이터센터 등)이었다.
시간 창(48시간)은 며칠 간격으로 반복되는 제목("코스피 급등")이 하나로 엮이는 것을 막는다.

증분: cluster_id가 이미 있는 기사끼리는 다시 비교하지 않는다(지난 실행에서 확정). 새 기사만
전체와 비교하므로 비용은 O(새 기사 수 × 전체)다. 새 기사가 기존 묶음 둘에 모두 걸리면 둘을 합친다.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

SIMILARITY_MIN = 0.20
WINDOW_HOURS = 48
_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_NON_WORD = re.compile(r"[^0-9A-Za-z가-힣]")


def title_key(title: str) -> str:
    """비교용 키: [말머리]·(괄호) 제거 후 한글·영문·숫자만 남긴다."""
    text = unicodedata.normalize("NFC", title)
    return _NON_WORD.sub("", _BRACKETS.sub(" ", text))


def _bigrams(text: str) -> set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _jaccard(x: set[str], y: set[str]) -> float:
    union = len(x | y)
    return len(x & y) / union if union else 0.0


def similarity(a: str, b: str) -> float:
    """두 제목의 bigram Jaccard 유사도(0~1)."""
    return _jaccard(_bigrams(title_key(a)), _bigrams(title_key(b)))


def _when(rec: dict) -> float:
    return datetime.fromisoformat(rec.get("published") or rec["fetched_at"]).timestamp()


class _UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        ri, rj = self.find(i), self.find(j)
        self.parent[max(ri, rj)] = min(ri, rj)


def _join_existing(records: list[dict], uf: _UnionFind) -> None:
    """같은 cluster_id를 가진 기존 기사끼리 묶어 둔다(재비교 없이)."""
    first: dict[str, int] = {}
    for i, rec in enumerate(records):
        cid = rec.get("cluster_id")
        if cid:
            uf.union(first.setdefault(cid, i), i)


def assign_clusters(records: list[dict]) -> list[dict]:
    """각 기사에 cluster_id를 붙인 새 목록을 돌려준다(입력 불변).

    기존 cluster_id는 유지하고, 같은 묶음의 새 기사는 가장 앞 기사의 id를 물려받는다.
    """
    n = len(records)
    uf = _UnionFind(n)
    _join_existing(records, uf)
    grams = [_bigrams(title_key(r["title"])) for r in records]
    times = [_when(r) for r in records]
    window_s = WINDOW_HOURS * 3600
    new_idx = [i for i, r in enumerate(records) if not r.get("cluster_id")]
    for i in new_idx:
        for j in range(n):
            # 기존끼리는 비교 안 함. 새 기사끼리는 뒤쪽 기사의 차례에 한 번만 비교한다.
            if j == i or (j > i and not records[j].get("cluster_id")):
                continue
            if abs(times[i] - times[j]) <= window_s and _jaccard(grams[i], grams[j]) >= SIMILARITY_MIN:
                uf.union(i, j)
    label: dict[int, str] = {}
    for i, rec in enumerate(records):          # 앞에서부터: 기존 id가 있으면 묶음 대표 id로
        label.setdefault(uf.find(i), rec.get("cluster_id") or f"c_{rec['id']}")
    return [{**rec, "cluster_id": label[uf.find(i)]} for i, rec in enumerate(records)]
