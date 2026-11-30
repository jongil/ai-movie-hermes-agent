"""인기 신호 (결정론, LLM 없음): 유튜브 뉴스 채널 업로드 매칭 + 한경 많이 본 뉴스 순위 → 인기 점수.

계획: 루트 `plans/20261130-1117-hermes-news-popularity-archive.md` Phase 2.

- 유튜브는 사건마다 검색(search.list, 100유닛)하지 않는다. 주요 뉴스 채널의 최근 업로드 목록
  (playlistItems, 1유닛/50개)을 받아 사건 제목과 bigram 유사도로 맞춘다(실측: 회차당 약 40유닛, 매칭 정밀도 7/7).
- 점수 = 보도 언론사 수 0.5 + 한경 순위 0.2 + 유튜브 0.3. 매칭이 없으면 그 신호는 0(가점 방식).
- 신호를 하나도 못 모으면 기존 선별 순서를 그대로 쓴다(폴백). 어떤 실패도 다이제스트를 막지 않는다.
- API 키는 `YOUTUBE_API_KEY` 한 줄만 읽고, 로그·예외 메시지에는 가린 채로만 남긴다.
- 하루 사용량을 기록하고 DAILY_UNIT_CAP을 넘기면 유튜브 단계를 건너뛴다.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, quote_plus, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))

from news_cluster import similarity  # noqa: E402
from news_collect import READ_DEADLINE_S, USER_AGENT, RobotsCache, _read_body, http_get, throttled  # noqa: E402

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent.parent / "profiles" / "trend-researcher" / ".env"
USAGE_PATH = HERE / "youtube_usage.json"
YOUTUBE_API = "https://www.googleapis.com/youtube/v3/"
HANKYUNG_RANKING_URL = "https://www.hankyung.com/ranking"
KST = timezone(timedelta(hours=9))
TIMEOUT_S = 10

# 업로드 재생목록 ID(채널 ID의 UC → UU). 2026-11-30 실측 확정. 공영·보도전문·종편·경제방송 균형(채널 정치 중립)
YOUTUBE_CHANNELS = {
    "연합뉴스TV": "UUTHCOPwqNfZ0uiKOvFyhGwg",
    "YTN": "UUhlgI3UHCOnwUGzWzbJ3H5w",
    "KBS News": "UUcQTRi69dsVYHN3exePtZ1A",
    "MBCNEWS": "UUF4Wxdo3inmxP-Y59wXDsFw",
    "SBS 뉴스": "UUkinYTS9IHqOEwR1Sze2JTw",
    "JTBC News": "UUsU-I-vHLiaMfV_ceaYz5rQ",
    "채널A News": "UUfq4V1DAuaojnr2ryvWNysw",
    "뉴스TVCHOSUN": "UUWlV3Lz_55UaX4JsMj-z__Q",
    "MBN News": "UUG9aFJTZ-lMCHAiO1KJsirg",
    "한국경제TV": "UUF8AeLlUbEpKju6v1H6p8Eg",
    "매일경제TV": "UUnfwIKyFYRuqZzzKBDt6JOA",
    "SBS Biz 뉴스": "UUbMjg2EvXs_RUGW-KrdM3pw",
}
VIDEO_WINDOW_H = 48
MAX_PAGES = 6                 # 채널당 최대 300개(큰 채널은 48시간에 150개 넘게 올린다)
DAILY_UNIT_CAP = 8_000        # 하루 한도 10,000의 안전선
VIDEO_MATCH_MIN = 0.20        # 가장 비슷한 영상 1개의 하한(실측: 0.20 이상 첫 매칭은 모두 같은 사건)
EXTRA_VIDEO_MATCH_MIN = 0.40  # 추가 영상의 하한(실측: 0.26 다른 사건 영상이 붙어 조회수가 부풀었다)
RANK_TITLE_MATCH_MIN = 0.30
MAX_VIDEOS_PER_ISSUE = 3
WEIGHTS = {"outlets": 0.5, "rank": 0.2, "youtube": 0.3}
OUTLETS_CAP = 8
ENGAGEMENT_FULL = 1_000_000   # 조회+댓글×10 이 값이면 유튜브 점수 만점(로그 척도)
COMMENT_WEIGHT = 10

HttpGet = Callable[[str, float], tuple[int, bytes]]
MAX_RANKING_BYTES = 2_000_000     # 한경 랭킹 응답 상한(정상 약 200KB)
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


# ── 키 ────────────────────────────────────────────────────────────────

def load_api_key(env: dict | None = None, env_file: str | Path = ENV_FILE) -> str | None:
    """환경 변수 → .env 파일의 `YOUTUBE_API_KEY=` 한 줄. 다른 줄은 해석하지 않는다. 없으면 None."""
    env = os.environ if env is None else env
    value = (env.get("YOUTUBE_API_KEY") or "").strip()
    if not value:
        try:
            lines = Path(env_file).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        line = next((ln for ln in lines if ln.startswith("YOUTUBE_API_KEY=")), "")
        value = line.split("=", 1)[1].strip().strip("\"'") if line else ""
    return value or None


def redact(message: str, key: str | None) -> str:
    """키 원문과 URL 인코딩된 형태를 모두 가린다."""
    if not key:
        return message
    for form in {key, quote(key, safe=""), quote_plus(key)}:
        message = message.replace(form, "***")
    return message


def _nonneg(value) -> int:
    """API 숫자 문자열 → 0 이상의 정수. 숫자가 아니면 ValueError."""
    return max(0, int(value))


# ── 할당량 ─────────────────────────────────────────────────────────────

def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class UsageLedger:
    """KST 날짜별 유튜브 사용 유닛. 날짜가 바뀌면 0부터. 한도를 넘는 지출은 거부한다."""

    def __init__(self, path: str | Path, today: str, cap: int = DAILY_UNIT_CAP):
        self.path, self.today, self.cap = Path(path), today, cap
        self.units = self._load()

    def _load(self) -> int:
        if not self.path.exists():
            return 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return _nonneg(data["units"]) if data.get("date") == self.today else 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("유튜브 사용량 파일 손상: 0부터 다시 센다(%s)", self.path.name)
            return 0

    def try_spend(self, units: int) -> bool:
        if self.units + units > self.cap:
            return False
        self.units += units
        _atomic_write(self.path, json.dumps({"date": self.today, "units": self.units}))
        return True


# ── 유튜브 ─────────────────────────────────────────────────────────────

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """키가 쿼리스트링에 든 요청은 리다이렉트를 따라가지 않는다(키가 다른 호스트로 실려 가지 않게)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("YouTube API 리다이렉트 거부")


_API_OPENER = urllib.request.OpenerDirector()
for _h in (urllib.request.HTTPSHandler(), _NoRedirect(), urllib.request.HTTPErrorProcessor(),
           urllib.request.HTTPDefaultErrorHandler()):
    _API_OPENER.add_handler(_h)


def api_http_get(url: str, timeout: float) -> tuple[int, bytes]:
    """YouTube API 전용 GET: https만, 리다이렉트 없음, 응답 크기·읽기 시간 상한."""
    if not url.startswith(YOUTUBE_API):
        raise urllib.error.URLError("YouTube API 주소가 아님")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _API_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, _read_body(resp, time.monotonic() + READ_DEADLINE_S)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _api_json(get: HttpGet, key: str, endpoint: str, params: dict) -> dict:
    status, body = get(YOUTUBE_API + endpoint + "?" + urlencode({**params, "key": key}), TIMEOUT_S)
    if status != 200:
        raise RuntimeError(f"YouTube {endpoint} HTTP {status}")
    return json.loads(body)


def _published(item: dict) -> datetime:
    return datetime.fromisoformat(item["snippet"]["publishedAt"].replace("Z", "+00:00"))


def fetch_channel_videos(get: HttpGet, key: str, channels: dict[str, str], now: str,
                         ledger: UsageLedger, hours: int = VIDEO_WINDOW_H) -> list[dict]:
    """채널별 최근 hours 업로드 [{channel, id, title}]. 채널 하나가 실패해도 나머지는 계속한다."""
    cutoff = datetime.fromisoformat(now) - timedelta(hours=hours)
    videos: list[dict] = []
    for name, playlist in channels.items():
        token = None
        try:
            for _ in range(MAX_PAGES):
                if not ledger.try_spend(1):
                    log.warning("유튜브 하루 사용량 한도(%d) 도달: 남은 채널 건너뜀", ledger.cap)
                    return videos
                params = {"part": "snippet", "playlistId": playlist, "maxResults": 50}
                page = _api_json(get, key, "playlistItems", {**params, **({"pageToken": token} if token else {})})
                items = page.get("items", [])
                videos += [{"channel": name, "id": it["snippet"]["resourceId"]["videoId"], "title": it["snippet"]["title"]}
                           for it in items if _published(it) >= cutoff
                           and _VIDEO_ID.fullmatch(str(it["snippet"]["resourceId"]["videoId"]))]
                token = page.get("nextPageToken")
                if not token or not items or _published(items[-1]) < cutoff:
                    break
        except Exception as exc:  # noqa: BLE001 — 채널 단위 격리
            log.warning("유튜브 채널 %s 실패: %s", name, redact(str(exc), key))
    return videos


def fetch_video_stats(get: HttpGet, key: str, ids: list[str], ledger: UsageLedger) -> dict[str, dict]:
    """{video_id: {views, comments}}. 50개씩 1유닛."""
    stats: dict[str, dict] = {}
    for k in range(0, len(ids), 50):
        if not ledger.try_spend(1):
            log.warning("유튜브 하루 사용량 한도(%d) 도달: 통계 일부 건너뜀", ledger.cap)
            break
        for v in _api_json(get, key, "videos", {"part": "statistics", "id": ",".join(ids[k:k + 50])}).get("items", []):
            try:                                   # 항목 하나가 깨져도 나머지 통계는 쓴다
                vid = v["id"]
                if not _VIDEO_ID.fullmatch(str(vid)):
                    continue
                st = v.get("statistics") or {}
                stats[vid] = {"views": _nonneg(st.get("viewCount", 0)), "comments": _nonneg(st.get("commentCount", 0))}
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    return stats


def _matching_videos(issue: dict, videos: list[dict]) -> list[dict]:
    scored = [(max(similarity(t, v["title"]) for t in issue["titles"]), v) for v in videos]
    hits = sorted((sv for sv in scored if sv[0] >= VIDEO_MATCH_MIN), key=lambda sv: -sv[0])
    kept = hits[:1] + [sv for sv in hits[1:] if sv[0] >= EXTRA_VIDEO_MATCH_MIN]
    return [v for _, v in kept[:MAX_VIDEOS_PER_ISSUE]]


def youtube_signal(issue: dict, videos: list[dict], stats: dict[str, dict]) -> dict | None:
    """사건과 맞는 영상(최대 3개)의 조회·댓글 합계. 맞는 영상이 없으면 None."""
    matched = _matching_videos(issue, videos)
    if not matched:
        return None
    rows = [{**v, "url": f"https://www.youtube.com/watch?v={v['id']}", **stats.get(v["id"], {"views": 0, "comments": 0})}
            for v in matched]
    rows = [{**r, "views": max(0, int(r["views"])), "comments": max(0, int(r["comments"]))} for r in rows]
    return {"views": sum(r["views"] for r in rows), "comments": sum(r["comments"] for r in rows), "videos": rows}


# ── 한경 랭킹 ──────────────────────────────────────────────────────────

_RANK_MARK = '<em class="rank'
_RANK_NUM = re.compile(r'[^>]{0,200}>\s*(\d{1,3})\s*</em>')
_ARTICLE_HREF = re.compile(r'href="(https://www\.hankyung\.com/article/[0-9A-Za-z]{1,40})(?:[?#][^"]{0,500})?"')
_INNER_TAG = re.compile(r"<[^<>]{0,300}>")
_OPEN_TAG_END = re.compile(r"""(?:[^>"']|"[^"]{0,500}"|'[^']{0,500}'){0,2000}>""")  # 따옴표 안의 >는 건너뛴다
RANK_CHUNK = 3000             # 순위 표시 하나 뒤에서 기사 링크를 찾는 범위(다음 순위 항목을 넘지 않는다)


def parse_hankyung_ranking(html: str) -> list[tuple[int, str, str]]:
    """[(순위, 기사 URL, 제목)] — 같은 URL은 처음 나온 것만. 쿼리·프래그먼트는 뗀다.

    순위 표시(`<em class="rank`)마다 문서를 잘라 그 조각 안에서만 링크를 찾는다(선형 시간, 순위가 다음 기사로 밀리지 않음).
    """
    seen: set[str] = set()
    out = []
    for chunk in html[:MAX_RANKING_BYTES].split(_RANK_MARK)[1:]:
        chunk = chunk[:RANK_CHUNK]
        num, href = _RANK_NUM.match(chunk), _ARTICLE_HREF.search(chunk)
        if not num or not href:
            continue
        rest = chunk[href.end():]
        tag_end = _OPEN_TAG_END.match(rest)
        start = tag_end.end() if tag_end else rest.find(">") + 1   # 따옴표가 짝이 안 맞으면 첫 > 로 폴백
        close = rest.find("</a>", start) if start > 0 else -1
        if close < 0:
            continue
        title = re.sub(r"\s+", " ", _INNER_TAG.sub(" ", rest[start:close])).strip()
        url = href.group(1)
        if title and url not in seen:
            seen.add(url)
            out.append((int(num.group(1)), url, title))
    return out


def rank_signal(issue: dict, ranking: list[tuple[int, str, str]]) -> int | None:
    """사건의 한경 순위: 출처 URL이 랭킹에 있으면 그 순위, 아니면 제목 유사도 RANK_TITLE_MATCH_MIN 이상인 최고 순위."""
    urls = {s["url"] for s in issue["sources"]}
    by_url = [r for r, u, _ in ranking if u in urls]
    if by_url:
        return min(by_url)
    by_title = [r for r, _, t in ranking if max(similarity(x, t) for x in issue["titles"]) >= RANK_TITLE_MATCH_MIN]
    return min(by_title) if by_title else None


def fetch_hankyung_ranking(get: HttpGet) -> list[tuple[int, str, str]]:
    if not RobotsCache(get).allowed(HANKYUNG_RANKING_URL):
        raise RuntimeError("한경 랭킹 robots.txt 불허")
    status, body = get(HANKYUNG_RANKING_URL, TIMEOUT_S)
    if status != 200:
        raise RuntimeError(f"한경 랭킹 HTTP {status}")
    ranking = parse_hankyung_ranking(body[:MAX_RANKING_BYTES].decode("utf-8", "replace"))
    if not ranking:
        log.warning("한경 랭킹 파싱 0건: 페이지 구조가 바뀌었는지 확인 필요")
    return ranking


# ── 점수 ──────────────────────────────────────────────────────────────

def popularity_score(issue: dict, rank: int | None, youtube: dict | None) -> float:
    """언론사 수(상한 8) 0.5 + 한경 순위(1/순위) 0.2 + 유튜브(로그 척도) 0.3. 없는 신호는 0."""
    score = WEIGHTS["outlets"] * min(len(issue["outlets"]), OUTLETS_CAP) / OUTLETS_CAP
    if rank:
        score += WEIGHTS["rank"] / rank
    if youtube:
        try:
            engagement = _nonneg(youtube.get("views", 0)) + COMMENT_WEIGHT * _nonneg(youtube.get("comments", 0))
        except (TypeError, ValueError):
            engagement = 0
        score += WEIGHTS["youtube"] * min(1.0, math.log10(engagement + 1) / math.log10(ENGAGEMENT_FULL))
    return score


def apply_popularity(picked: dict[str, list[dict]], signals: dict, per_field: int) -> dict[str, list[dict]]:
    """분야별로 인기 점수 내림차순 정렬(동점은 기존 순서) 후 per_field만 남기고 "popularity"를 붙인다.

    신호를 하나도 못 모았으면 정렬하지 않는다(기존 선별 순서 = 폴백). 입력은 바꾸지 않는다.
    """
    has_signal = bool(signals.get("ranking") or signals.get("youtube"))
    out: dict[str, list[dict]] = {}
    for field, issues in picked.items():
        rows = []
        for i in issues:
            rank = signals.get("ranking", {}).get(i["cluster_id"])
            yt = signals.get("youtube", {}).get(i["cluster_id"])
            rows.append({**i, "popularity": {"score": popularity_score(i, rank, yt), "hankyung_rank": rank, "youtube": yt}})
        if has_signal:
            rows.sort(key=lambda r: r["popularity"]["score"], reverse=True)   # 안정 정렬: 동점은 기존 순서
        out[field] = rows[:max(per_field, 0)]
    return out


# ── 수집 ──────────────────────────────────────────────────────────────

def _youtube_signals(issues: list[dict], now: str, get: HttpGet, key: str, ledger: UsageLedger) -> dict:
    videos = fetch_channel_videos(get, key, YOUTUBE_CHANNELS, now, ledger)
    matched = {}
    for i in issues:                           # 사건 하나가 깨져도 나머지는 계속
        try:
            matched[i["cluster_id"]] = _matching_videos(i, videos)
        except Exception as exc:  # noqa: BLE001
            log.warning("유튜브 매칭 건너뜀: %r", str(exc)[:200])
    ids = sorted({v["id"] for vs in matched.values() for v in vs})
    stats = fetch_video_stats(get, key, ids, ledger) if ids else {}
    signals = {}
    for i in issues:
        try:
            sig = youtube_signal(i, videos, stats)
        except Exception:  # noqa: BLE001
            continue
        if sig:
            signals[i["cluster_id"]] = sig
    return signals


def collect_signals(issues: list[dict], now: str, get: HttpGet | None = None, api_key: str | None = None,
                    usage_path: str | Path = USAGE_PATH, api_get: HttpGet | None = None) -> dict:
    """{"ranking": {cluster_id: 순위}, "youtube": {cluster_id: 신호}}. 단계·사건 단위 실패는 격리, 절대 예외를 내지 않는다.

    get은 한경 랭킹(robots 포함), api_get은 YouTube API. 키가 실린 요청이 리다이렉트·프록시를 타지 않도록
    api_get은 get과 절대 섞지 않는다(주입하지 않으면 항상 api_http_get).
    """
    get = get or throttled(http_get, time.sleep, time.monotonic)
    api_get = api_get or throttled(api_http_get, time.sleep, time.monotonic)
    signals: dict = {"ranking": {}, "youtube": {}}
    try:
        ranking = fetch_hankyung_ranking(get)
        for i in issues:
            try:
                r = rank_signal(i, ranking)
            except Exception:  # noqa: BLE001 — 깨진 사건 하나만 건너뛴다
                continue
            if r:
                signals["ranking"][i["cluster_id"]] = r
    except Exception as exc:  # noqa: BLE001
        log.warning("한경 랭킹 건너뜀: %s", redact(str(exc), api_key))
    if not api_key:
        log.warning("YOUTUBE_API_KEY 미설정: 유튜브 신호 건너뜀")
        return signals
    try:
        today = datetime.fromisoformat(now).astimezone(KST).date().isoformat()
        signals["youtube"] = _youtube_signals(issues, now, api_get, api_key, UsageLedger(usage_path, today))
    except Exception as exc:  # noqa: BLE001
        log.warning("유튜브 신호 건너뜀: %s", redact(str(exc), api_key))
    return signals
