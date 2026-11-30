"""선정 기사 본문 날짜별 보관 (결정론, LLM 없음).

계획: 루트 `plans/20261130-1117-hermes-news-popularity-archive.md` Phase 3.

- 다이제스트에 선정된 기사만 본문을 받아 `archive/YYYY/YYYY-MM-DD.jsonl`(검색·연계용)과 `.md`(사람이 읽는 용도)로 남긴다.
  날짜·회차(아침/저녁)는 KST 기준. 영구 보관(14일 정리 대상 아님), git 제외.
- **내부 보관 전용**: 외부 공유·게시 금지, 작가 LLM 입력 금지(대표님 결정 2026-11-30). 연계는 제목·링크·인기 수치만.
- robots.txt 확인, 같은 호스트 1초 간격, 응답 5MB 상한(news_collect.http_get). 본문 추출이 실패하면 RSS 요약문으로 대신하고
  `body_source`에 표시한다. 어떤 실패도 예외로 내보내지 않는다.
- 같은 `digest_id`는 다시 보관하지 않는다(재실행해도 중복 없음, 본문도 다시 받지 않음). 기존 줄은 깨져 있어도 지우지 않는다.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from news_collect import RobotsCache, http_get, throttled  # noqa: E402

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
ARCHIVE_DIR = HERE / "archive"
KST = timezone(timedelta(hours=9))
TIMEOUT_S = 10
BODY_MIN_CHARS = 200          # 이보다 짧으면 추출 실패로 보고 다음 출처를 본다
BODY_MAX_CHARS = 20_000
NOTICE = "> 내부 보관용 자료예요. 외부 공유·게시와 작가 LLM 입력은 금지예요(대표님 결정 2026-11-30)."

HttpGet = Callable[[str, float], tuple[int, bytes]]

# ── 본문 추출 ──────────────────────────────────────────────────────────

_INLINE = {"a", "b", "strong", "em", "span", "i", "u", "font", "br", "sup", "sub", "mark", "small"}
_SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside", "figcaption", "button", "form",
         "iframe", "svg", "select", "template"}
_VOID = {"br", "img", "hr", "meta", "link", "input", "source", "wbr", "col", "area", "base", "embed", "param", "track"}
_BLOCK = {"p", "div", "li", "h2", "h3", "h4", "section", "article"}
_JUNK_LINES = {"광고", "이미지 확대", "AD"}
_CHARSET = re.compile(rb"""charset\s*=\s*["']?([A-Za-z0-9_-]+)""")
_TAG = re.compile(r"<[^>]+>")


class _DensityParser(HTMLParser):
    """텍스트가 가장 많이 직접 달린 블록을 본문으로 본다(<p> 안 텍스트는 부모 블록 몫)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.counter = 0
        self.skip = 0
        self.score: dict[int, int] = {}
        self.segments: list[tuple[str, frozenset[int]]] = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag == "br":
                self.segments.append(("\n", frozenset(i for _, i in self.stack)))
            return
        self.counter += 1
        self.stack.append((tag, self.counter))
        if tag in _SKIP:
            self.skip += 1
        if tag in _BLOCK:
            self.segments.append(("\n", frozenset(i for _, i in self.stack)))

    def handle_endtag(self, tag):
        for k in range(len(self.stack) - 1, -1, -1):
            if self.stack[k][0] == tag:
                self.skip -= sum(1 for t, _ in self.stack[k:] if t in _SKIP)
                del self.stack[k:]
                return

    def handle_data(self, data):
        text = data.strip()
        if self.skip or not text:
            return
        blocks = [x for x in self.stack if x[0] not in _INLINE]
        if not blocks:
            return
        owner = blocks[-2] if blocks[-1][0] == "p" and len(blocks) > 1 else blocks[-1]
        self.score[owner[1]] = self.score.get(owner[1], 0) + len(text)
        self.segments.append((data, frozenset(i for _, i in self.stack)))


def _clean(text: str) -> str:
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines()]
    kept = [ln for ln in lines if ln and ln not in _JUNK_LINES]
    return "\n".join(kept)[:BODY_MAX_CHARS]


def _chosun_body(html: str) -> str | None:
    """조선일보(Arc): HTML에는 제목만 있고 본문은 `Fusion.globalContent` JSON의 text 요소에 있다."""
    start = html.find("Fusion.globalContent")
    if start < 0:
        return None
    eq = html.find("=", start)
    try:
        data, _ = json.JSONDecoder().raw_decode(html[eq + 1:].lstrip())
    except ValueError:
        return None
    elements = data.get("content_elements", []) if isinstance(data, dict) else []
    paras = [_TAG.sub("", e.get("content", "")) for e in elements
             if isinstance(e, dict) and e.get("type") == "text" and isinstance(e.get("content"), str)]
    return "\n".join(p for p in paras if p.strip()) or None


def extract_body(html: str) -> str:
    """기사 HTML → 본문 텍스트(최대 BODY_MAX_CHARS). 못 찾으면 빈 문자열."""
    special = _chosun_body(html)
    if special:
        return _clean(special)
    parser = _DensityParser()
    parser.feed(html)
    parser.close()
    if not parser.score:
        return ""
    winner = max(parser.score, key=parser.score.get)
    return _clean("".join(d for d, anc in parser.segments if winner in anc))


def decode_html(raw: bytes) -> str:
    m = _CHARSET.search(raw[:4096])
    encoding = m.group(1).decode("ascii") if m else "utf-8"
    try:
        return raw.decode(encoding, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


# ── 수집 ──────────────────────────────────────────────────────────────

def fetch_body(issue: dict, get: HttpGet, robots: RobotsCache | None = None) -> dict:
    """출처를 순서대로 시도해 첫 번째로 충분한 본문을 쓴다. 모두 실패하면 첫 출처의 RSS 요약문."""
    robots = robots or RobotsCache(get)
    sources = issue.get("sources") or []
    for src in sources:
        url = src.get("url", "")
        try:
            if not robots.allowed(url):
                log.info("robots 불허로 본문 건너뜀: %s", url)
                continue
            status, raw = get(url, TIMEOUT_S)
            if status != 200:
                continue
            body = extract_body(decode_html(raw))
            if len(body) >= BODY_MIN_CHARS:
                return {"body": body, "body_source": "article", "body_url": url}
        except Exception as exc:  # noqa: BLE001 — 출처 단위 격리
            log.warning("본문 수집 실패 %s: %s", url, exc)
    first = sources[0] if sources else {}
    return {"body": first.get("snippet", ""), "body_source": "rss_snippet", "body_url": first.get("url", "")}


# ── 보관 ──────────────────────────────────────────────────────────────

def _kst(now: str) -> datetime:
    return datetime.fromisoformat(now).astimezone(KST)


def _read_lines(path: Path) -> tuple[list[str], list[dict]]:
    """(원문 줄, 해석된 기록). 깨진 줄은 원문으로만 남긴다."""
    if not path.exists():
        return [], []
    raw = path.read_bytes().decode("utf-8", "replace").splitlines()
    rows = []
    for line in raw:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            log.warning("%s: 깨진 줄 보존(해석 생략)", path.name)
            continue
        if isinstance(rec, dict):
            rows.append(rec)
    return raw, rows


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _record(field: str, order: int, issue: dict, body: dict, digest_id: str, now: str) -> dict:
    local = _kst(now)
    return {
        "digest_id": digest_id, "date": local.date().isoformat(), "slot": "아침" if local.hour < 12 else "저녁",
        "field": field, "order": order, "cluster_id": issue["cluster_id"], "title": issue["title"],
        "outlets": issue.get("outlets", []),
        "sources": [{"name": s.get("name"), "url": s.get("url")} for s in issue.get("sources", [])],
        "popularity": issue.get("popularity"), **body, "archived_at": now,
    }


def _popularity_line(pop: dict | None) -> str:
    if not pop:
        return ""
    parts = []
    yt = pop.get("youtube")
    if yt:
        parts.append(f"유튜브 조회 {yt.get('views', 0):,}·댓글 {yt.get('comments', 0):,}")
    if pop.get("hankyung_rank"):
        parts.append(f"한경 많이 본 {pop['hankyung_rank']}위")
    return " · ".join(parts)


def render_markdown(date: str, rows: list[dict]) -> str:
    """하루치 기록 → 마크다운(회차 → 분야 → 기사 순, 기록된 순서 유지)."""
    out = [f"# 뉴스 아카이브 {date}", "", NOTICE]
    seen_digest, seen_field = None, None
    for r in rows:
        if r.get("digest_id") != seen_digest:
            seen_digest, seen_field = r.get("digest_id"), None
            out += ["", f"## {r.get('slot', '')} · `{seen_digest}`"]
        if r.get("field") != seen_field:
            seen_field = r.get("field")
            out += ["", f"### {seen_field}"]
        links = " · ".join(f"[{s.get('name')}]({s.get('url')})" for s in r.get("sources") or [])
        pop = _popularity_line(r.get("popularity"))
        out += ["", f"#### {r.get('title', '')}", f"- 출처: {links}"]
        if pop:
            out.append(f"- 인기: {pop}")
        out.append(f"- 본문 출처: {r.get('body_source', '')} {r.get('body_url', '')}")
        out += ["", r.get("body", "")]
    return "\n".join(out) + "\n"


def archive(picked: dict[str, list[dict]], digest_id: str, now: str, get: HttpGet | None = None,
            root: str | Path = ARCHIVE_DIR) -> dict:
    """선정 기사({분야: [이슈]})의 본문을 받아 그날 파일에 덧붙인다. 같은 digest_id면 아무것도 하지 않는다."""
    local = _kst(now)
    day = local.date().isoformat()
    jsonl = Path(root) / f"{local.year:04d}" / f"{day}.jsonl"
    md = jsonl.with_suffix(".md")
    raw, rows = _read_lines(jsonl)
    if any(r.get("digest_id") == digest_id for r in rows):
        return {"jsonl": str(jsonl), "md": str(md), "added": 0, "skipped": True}
    get = get or throttled(http_get, time.sleep, time.monotonic)
    robots = RobotsCache(get)
    new = [_record(field, k + 1, it, fetch_body(it, get, robots), digest_id, now)
           for field, issues in picked.items() for k, it in enumerate(issues)]
    lines = raw + [json.dumps(r, ensure_ascii=False) for r in new]
    _atomic_write(jsonl, "\n".join(lines) + "\n")
    _atomic_write(md, render_markdown(day, rows + new))
    return {"jsonl": str(jsonl), "md": str(md), "added": len(new), "skipped": False}
