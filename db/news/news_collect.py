"""뉴스 수집 (결정론, LLM 없음): sources.json의 RSS → 파싱 → 중복 제거 → 묶기 → 보존 정리 → 저장.

- robots.txt 준수(RFC 9309): 4xx = 허용, 5xx·접속 실패 = 보수적으로 불허.
- 소스별 실패 격리: 어떤 예외든 그 소스만 errors에 남기고 나머지는 계속한다.
- 같은 호스트 요청(robots 포함)은 HOST_INTERVAL_S 이상 간격.
- 전체 데드라인(DEADLINE_S)을 넘기면 남은 소스를 건너뛰고 지금까지 모은 것을 저장한다(cron 스크립트 제한 3600초 안, 다이제스트 전체도 수 분 안에 끝나게).
- 동시 실행은 flock으로 막는다: 잠금을 못 잡으면 아무것도 쓰지 않고 건너뛴다.

CLI:
    python3 news_collect.py run                 # 수집 1회, 요약 JSON 출력
    python3 news_collect.py list --hours 24     # 최근 기사 목록
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from news_cluster import assign_clusters  # noqa: E402
from news_feeds import FeedError, parse_feed  # noqa: E402
from news_store import load, merge, prune, save_all  # noqa: E402

HERE = Path(__file__).resolve().parent
SOURCES_PATH = HERE / "sources.json"
STORE_PATH = HERE / "articles.jsonl"
ROBOTS_TOKEN = "siasa-news-digest"          # robots.txt 매칭용 단순 토큰
USER_AGENT = f"Mozilla/5.0 (compatible; {ROBOTS_TOKEN}/1.0)"
FETCH_TIMEOUT_S = 8
MAX_FEED_BYTES = 5_000_000
READ_CHUNK = 65_536
READ_DEADLINE_S = 20     # 응답 하나를 다 읽는 데 쓰는 최대 시간(소켓 timeout은 연산 단위라 따로 둔다)
READ_TIMEOUT_FACTOR = 2.5   # 읽기 마감 = min(READ_DEADLINE_S, timeout × 이 값): 짧은 timeout이면 읽기도 짧게
MIN_REQUEST_TIMEOUT_S = 1.0
HOST_INTERVAL_S = 1.0
DEADLINE_S = 90
RETENTION_DAYS = 14
STALE_DAYS = 7          # 최신 기사가 이보다 오래되면 갱신 중단 피드(JTBC 2024-10 정지 실측)
FUTURE_SLACK_H = 1      # 이보다 미래인 발행 시각은 시간대 오류로 보고 비움(매경 '+09:00' 실측)
REQUIRED_FIELDS = ("id", "name", "url", "field", "leaning")

HttpGet = Callable[[str, float], tuple[int, bytes]]


class _HttpOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """http/https 외(ftp 등)로 가는 리다이렉트는 거부한다(기본 urllib은 ftp를 따라간다)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme not in ("http", "https"):
            raise urllib.error.URLError(f"http(s)가 아닌 리다이렉트 거부: {newurl[:80]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_HttpOnlyRedirect)


def _read_body(resp, deadline: float) -> bytes:
    """read1로 조금씩 읽으며 크기 상한과 전체 마감을 지킨다(느리게 흘리는 서버 방어)."""
    chunks: list[bytes] = []
    size = 0
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError(f"응답 읽기 {READ_DEADLINE_S}초 초과")
        chunk = resp.read1(READ_CHUNK)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > MAX_FEED_BYTES:
            raise ValueError(f"응답이 {MAX_FEED_BYTES}바이트 초과")
        chunks.append(chunk)


def http_get(url: str, timeout: float) -> tuple[int, bytes]:
    """기본 HTTP GET(stdlib). HTTP 오류 상태는 (status, b"")로, 접속·리다이렉트 거부·시간 초과는 OSError로."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    deadline = time.monotonic() + min(READ_DEADLINE_S, timeout * READ_TIMEOUT_FACTOR)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, _read_body(resp, deadline)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def load_sources(path: str | Path) -> list[dict]:
    """sources.json 검증: 필수 필드, http(s) URL, id 중복 금지."""
    sources = json.loads(Path(path).read_text(encoding="utf-8"))
    ids: set[str] = set()
    for s in sources:
        missing = [f for f in REQUIRED_FIELDS if not s.get(f)]
        if missing:
            raise ValueError(f"소스 {s.get('id')!r}: 필수 필드 누락 {missing}")
        if urlsplit(s["url"]).scheme not in ("http", "https"):
            raise ValueError(f"소스 {s['id']!r}: http(s) URL이 아님")
        if s["id"] in ids:
            raise ValueError(f"소스 id 중복: {s['id']!r}")
        ids.add(s["id"])
    return sources


def throttled(get: HttpGet, sleep: Callable[[float], None], clock: Callable[[], float]) -> HttpGet:
    """같은 호스트로 가는 모든 요청 사이에 HOST_INTERVAL_S 이상 간격을 둔다."""
    last_hit: dict[str, float] = {}

    def _get(url: str, timeout: float) -> tuple[int, bytes]:
        host = urlsplit(url).netloc
        if host in last_hit:
            wait = HOST_INTERVAL_S - (clock() - last_hit[host])
            if wait > 0:
                sleep(wait)
        try:
            return get(url, timeout)
        finally:
            last_hit[host] = clock()

    return _get


class RobotsCache:
    """호스트별 robots.txt를 한 번만 받아 판정한다. 받지 못하면(접속·서버 오류) 불허."""

    def __init__(self, get: HttpGet, token: str = ROBOTS_TOKEN):
        self._get, self._token = get, token
        self._rules: dict[str, urllib.robotparser.RobotFileParser | bool] = {}

    def _load(self, base: str) -> urllib.robotparser.RobotFileParser | bool:
        try:
            status, body = self._get(f"{base}/robots.txt", FETCH_TIMEOUT_S)
        except Exception:  # noqa: BLE001 — 어떤 실패든 보수적으로 불허
            return False
        if 400 <= status < 500:
            return True
        if status >= 500:
            return False
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(body.decode("utf-8", "replace").splitlines())
        return rp

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._rules:
            self._rules[base] = self._load(base)
        rule = self._rules[base]
        return rule if isinstance(rule, bool) else rule.can_fetch(self._token, url)


def _clear_future_dates(articles: list[dict], now: str) -> list[dict]:
    """발행 시각이 now + FUTURE_SLACK_H 보다 늦으면 시간대 오류로 보고 날짜만 비운다."""
    limit = datetime.fromisoformat(now) + timedelta(hours=FUTURE_SLACK_H)
    return [{**a, "published": None}
            if a["published"] and datetime.fromisoformat(a["published"]) > limit else a
            for a in articles]


def _check_freshness(articles: list[dict], now: str) -> list[dict]:
    """날짜가 있는 기사가 전부 STALE_DAYS보다 오래됐으면 갱신 중단 피드로 본다."""
    dates = [a["published"] for a in articles if a["published"]]
    cutoff = datetime.fromisoformat(now) - timedelta(days=STALE_DAYS)
    if dates and max(datetime.fromisoformat(d) for d in dates) < cutoff:
        raise RuntimeError(f"갱신 중단: 최신 기사 {max(dates)[:10]}")
    return articles


def _fetch_one(source: dict, get: HttpGet, now: str) -> list[dict]:
    status, body = get(source["url"], FETCH_TIMEOUT_S)
    if status != 200:
        raise RuntimeError(f"HTTP {status}")
    try:
        articles = parse_feed(body, source, now)
    except FeedError as exc:
        raise RuntimeError(str(exc)[:120]) from exc
    return _check_freshness(_clear_future_dates(articles, now), now)


def _error_text(exc: Exception) -> str:
    return str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {str(exc)[:100]}"


def collect(sources: list[dict], get: HttpGet, now: str,
            sleep: Callable[[float], None] = time.sleep,
            clock: Callable[[], float] = time.monotonic,
            deadline_s: float = DEADLINE_S) -> dict:
    """소스 전체 수집. {"articles": [...], "errors": {source_id: 사유}}."""
    start = clock()
    throttled_get = throttled(get, sleep, clock)

    def get_t(url: str, timeout: float) -> tuple[int, bytes]:
        """요청 시간을 전체 데드라인의 남은 시간 안으로 묶는다(마지막 소스가 데드라인을 크게 넘지 않게)."""
        remaining = deadline_s - (clock() - start)
        return throttled_get(url, max(MIN_REQUEST_TIMEOUT_S, min(timeout, remaining)))

    robots = RobotsCache(get_t)
    articles: list[dict] = []
    errors: dict[str, str] = {}
    for src in sources:
        if clock() - start > deadline_s:
            errors[src["id"]] = f"데드라인 {deadline_s}초 초과로 건너뜀"
            continue
        try:
            if not robots.allowed(src["url"]):
                errors[src["id"]] = "robots.txt 불허"
                continue
            articles.extend(_fetch_one(src, get_t, now))
        except Exception as exc:  # noqa: BLE001 — 소스 단위 격리(IncompleteRead·InvalidURL 등)
            errors[src["id"]] = _error_text(exc)
    return {"articles": articles, "errors": errors}


def _article_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def lock_path(store_path: str | Path) -> Path:
    p = Path(store_path)
    return p.with_name(f".{p.name}.lock")


def _run_locked(store_path: Path, sources_path: str | Path, get: HttpGet, now: str,
                sleep: Callable[[float], None]) -> dict:
    result = collect(load_sources(sources_path), get, now, sleep=sleep)
    fresh = [{**a, "id": _article_id(a["url"])} for a in result["articles"]]
    merged, added = merge(load(store_path), fresh)
    kept = assign_clusters(prune(merged, now=now, days=RETENTION_DAYS))
    save_all(kept, store_path)
    kept_ids = {r["id"] for r in kept}
    return {"added": sum(1 for a in added if a["id"] in kept_ids), "total": len(kept),
            "clusters": len({r["cluster_id"] for r in kept}), "errors": result["errors"]}


def run(store_path: str | Path, sources_path: str | Path, get: HttpGet, now: str,
        sleep: Callable[[float], None] = time.sleep) -> dict:
    """수집 1회: 병합 → 보존 정리 → 묶기 → 저장. 다른 수집이 실행 중이면 건너뛴다."""
    store = Path(store_path)
    store.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path(store), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"skipped": "다른 수집이 실행 중"}
        return _run_locked(store, sources_path, get, now, sleep)


def list_recent(store_path: str | Path, now: str, hours: int, limit: int) -> list[dict]:
    cutoff = datetime.fromisoformat(now) - timedelta(hours=hours)
    recent = [r for r in load(store_path)
              if datetime.fromisoformat(r.get("published") or r["fetched_at"]) >= cutoff]
    recent.sort(key=lambda r: r.get("published") or r["fetched_at"], reverse=True)
    return recent[:limit]


def _parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="시사베테랑 뉴스 수집")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="RSS 수집 1회")
    ls = sub.add_parser("list", help="최근 기사 목록")
    ls.add_argument("--hours", type=int, default=24)
    ls.add_argument("--limit", type=int, default=50)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    now = datetime.now(timezone.utc).isoformat()
    if args.cmd == "run":
        print(json.dumps(run(STORE_PATH, SOURCES_PATH, http_get, now), ensure_ascii=False))
    else:
        for r in list_recent(STORE_PATH, now, args.hours, args.limit):
            print(json.dumps({k: r.get(k) for k in ("published", "source_name", "cluster_id", "title", "url")},
                             ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
