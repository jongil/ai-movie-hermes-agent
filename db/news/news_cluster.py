"""같은 사건을 다룬 기사 묶기 (제목 문자 bigram Jaccard, 단일 연결, 시간 창).

임계값 0.20은 2026-11-29 실제 RSS 9개 소스 제목 399건으로 보정했다: 0.20 이상 쌍은
거의 전부 같은 사건(국민연금 202조, 동국제강 인사, GS 데이터센터 등)이었다.
시간 창(48시간)은 며칠 간격으로 반복되는 제목("코스피 급등")이 하나로 엮이는 것을 막는다.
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


def similarity(a: str, b: str) -> float:
    """두 제목의 bigram Jaccard 유사도(0~1)."""
    x, y = _bigrams(title_key(a)), _bigrams(title_key(b))
    return len(x & y) / len(x | y) if x | y else 0.0


def _when(rec: dict) -> datetime:
    return datetime.fromisoformat(rec.get("published") or rec["fetched_at"])


def _within(a: dict, b: dict) -> bool:
    return abs((_when(a) - _when(b)).total_seconds()) <= WINDOW_HOURS * 3600


def _find(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def assign_clusters(records: list[dict]) -> list[dict]:
    """각 기사에 cluster_id를 붙인 새 목록을 돌려준다(입력 불변).

    기존 cluster_id는 유지하고, 같은 묶음의 새 기사는 가장 앞 기사의 id를 물려받는다.
    """
    n = len(records)
    parent = list(range(n))
    keys = [title_key(r["title"]) for r in records]
    grams = [_bigrams(k) for k in keys]
    for i in range(n):
        for j in range(i + 1, n):
            union = grams[i] | grams[j]
            if not union or len(grams[i] & grams[j]) / len(union) < SIMILARITY_MIN:
                continue
            if _within(records[i], records[j]):
                ri, rj = _find(parent, i), _find(parent, j)
                parent[max(ri, rj)] = min(ri, rj)
    label: dict[int, str] = {}
    for i, rec in enumerate(records):          # 앞에서부터: 기존 id가 있으면 묶음 대표 id로
        root = _find(parent, i)
        label.setdefault(root, rec.get("cluster_id") or f"c_{rec['id']}")
    return [{**rec, "cluster_id": label[_find(parent, i)]} for i, rec in enumerate(records)]
