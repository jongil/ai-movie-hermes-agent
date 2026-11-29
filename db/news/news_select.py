"""다이제스트 선별 (결정론): 최근 기사 → 사건(cluster) 단위 이슈 → 점수 → 기출·최근 발송 제외 → 상위 N.

중요도는 묶음 크기가 아니라 **보도한 언론사 수**로 본다(연합 기상특보처럼 한 언론사의 정형 단신이
한 묶음이 되는 오탐을 실측했다). 기본 조건으로 2개 이상 언론사가 다룬 사건만 고른다.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from news_cluster import similarity

log = logging.getLogger(__name__)

MIN_OUTLETS = 2
COVERED_SIMILARITY = 0.25       # 기출 주제와 이 이상 비슷하면 제외
MAX_SOURCES_PER_ISSUE = 3
FIELD_KEYWORDS = {
    "경제": ("금리", "환율", "물가", "코스피", "코스닥", "증시", "주가", "경기", "수출", "관세", "가계부채", "대출"),
    "부동산": ("집값", "전세", "월세", "청약", "종부세", "재건축", "아파트", "주택", "분양", "공시가"),
    "정책": ("정부", "국회", "법안", "개정", "예산", "세금", "세제", "규제", "지원금", "정책"),
    "노후": ("연금", "국민연금", "노후", "은퇴", "고령", "퇴직", "기초연금"),
    "AI·일자리": ("AI", "인공지능", "일자리", "고용", "채용", "실업", "반도체", "임금", "노동"),
}


def _when(rec: dict) -> datetime:
    return datetime.fromisoformat(rec.get("published") or rec["fetched_at"])


def _usable(rec) -> bool:
    """선별에 쓸 수 있는 기사인가: 필수 문자열 필드 + 시간대가 있는 시각(발행 또는 수집)."""
    if not isinstance(rec, dict):
        return False
    if not all(isinstance(rec.get(k), str) and rec[k] for k in ("cluster_id", "source_name", "url", "title")):
        return False
    value = rec.get("published") or rec.get("fetched_at")
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def build_issues(articles: list[dict], now: str, hours: int) -> list[dict]:
    """최근 hours 안의 기사를 cluster_id로 묶어 이슈 목록을 만든다(언론사별 대표 기사 1개)."""
    cutoff = datetime.fromisoformat(now) - timedelta(hours=hours)
    groups: dict[str, list[dict]] = {}
    for a in articles:
        if not _usable(a):
            continue                     # 형태·시각이 깨진 기사는 건너뛴다(한 줄 때문에 매 회차 실패 알림이 나가지 않게)
        if _when(a) >= cutoff:
            groups.setdefault(a["cluster_id"], []).append(a)
    issues = []
    for cid, members in groups.items():
        members = sorted(members, key=_when, reverse=True)
        by_outlet: dict[str, dict] = {}
        for m in members:
            by_outlet.setdefault(m["source_name"], m)
        rep = max(by_outlet.values(), key=lambda m: len(m.get("snippet") or ""))
        issues.append({
            "cluster_id": cid,
            "title": rep["title"],
            "outlets": sorted(by_outlet),
            "latest": _when(members[0]).isoformat(),
            "sources": [{"name": n, "url": m["url"], "title": m["title"], "snippet": m.get("snippet") or ""}
                        for n, m in sorted(by_outlet.items())],
            "titles": [m["title"] for m in members],
        })
    return issues


def _keyword_hits(issue: dict) -> int:
    text = " ".join(issue["titles"])
    return sum(1 for words in FIELD_KEYWORDS.values() for w in words if w in text)


def score(issue: dict, now: str) -> float:
    """점수 = 언론사 수 × 3 + 분야 키워드(최대 4) + 최신성(24시간 안 선형, 최대 2)."""
    age_h = (datetime.fromisoformat(now) - datetime.fromisoformat(issue["latest"])).total_seconds() / 3600
    recency = max(0.0, 2.0 * (1 - age_h / 24))
    return len(issue["outlets"]) * 3 + min(_keyword_hits(issue), 4) + recency


def _is_covered(issue: dict, covered: list[str]) -> bool:
    return any(similarity(t, c) >= COVERED_SIMILARITY for t in issue["titles"] for c in covered)


def select(articles: list[dict], now: str, covered_titles: list[str], sent_cluster_ids: set[str],
           top_n: int = 5, hours: int = 24) -> list[dict]:
    """다이제스트에 올릴 이슈 상위 top_n(점수 내림차순, 각 이슈 sources는 최대 3곳)."""
    candidates = [i for i in build_issues(articles, now, hours)
                  if len(i["outlets"]) >= MIN_OUTLETS
                  and i["cluster_id"] not in sent_cluster_ids
                  and not _is_covered(i, covered_titles)]
    ranked = sorted(candidates, key=lambda i: score(i, now), reverse=True)[:top_n]
    return [{**i, "sources": i["sources"][:MAX_SOURCES_PER_ISSUE]} for i in ranked]


def _jsonl(path: str | Path) -> list:
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    for line in p.read_bytes().decode("utf-8", "replace").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            log.warning("%s: 깨진 줄 건너뜀", p.name)
    return rows


def recent_sent_cluster_ids(digests_path: str | Path, now: str, days: int = 3) -> set[str]:
    """최근 days일 안에 다이제스트로 보낸(또는 보냈을 수 있는) cluster_id. 아침·저녁 중복 발송 방지.

    digests.jsonl은 digest_id별로 `pending`(items 포함) → `sent`/`failed` 순으로 쌓인다.
    마지막 상태가 `failed`(확실한 게시 실패)인 회차만 빼고, `pending`(타임아웃 등 게시 여부 불확실)은
    보낸 것으로 친다. status가 없는 예전 형식 줄도 보낸 것으로 친다.
    """
    cutoff = datetime.fromisoformat(now) - timedelta(days=days)
    groups: dict[object, dict] = {}
    for row in _jsonl(digests_path):
        if not isinstance(row, dict):
            continue
        did = row.get("digest_id")
        group = groups.setdefault(did if isinstance(did, str) else object(), {})
        if "items" in row:
            group["sent_at"], group["items"] = row.get("sent_at"), row["items"]
        if "status" in row:
            group["status"] = row["status"]
    sent: set[str] = set()
    for group in groups.values():
        if group.get("status") == "failed" or "items" not in group:
            continue
        try:
            if datetime.fromisoformat(group["sent_at"]) >= cutoff:
                sent.update(it["cluster_id"] for it in group["items"])
        except (KeyError, TypeError, ValueError):
            continue
    return sent


def covered_titles(corpus_path: str | Path, queue_path: str | Path) -> list[str]:
    """이미 다룬 주제: 발행 corpus 제목 + 제작 큐 주제(상태 무관)."""
    titles = [r.get("title") for r in _jsonl(corpus_path) if isinstance(r, dict)]
    titles += [r.get("topic") for r in _jsonl(queue_path) if isinstance(r, dict)]
    return [t for t in titles if isinstance(t, str) and t.strip()]
