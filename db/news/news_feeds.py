"""RSS/Atom 파싱·정규화 (stdlib 전용, 의존성 0).

입력은 피드 원문 bytes, 출력은 기사 dict 목록. 네트워크·저장은 하지 않는다(news_collect 담당).
본문 전문은 다루지 않는다: RSS 요약문(description/summary)만 snippet으로 짧게 남긴다(저작권).

RSS 2.0, RSS 1.0(RDF), Atom을 네임스페이스와 무관하게 **로컬 태그명**으로 읽는다.
항목 하나가 깨져도(잘못된 링크 등) 그 항목만 건너뛴다.
"""
from __future__ import annotations

import html
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

log = logging.getLogger(__name__)

SNIPPET_MAX = 500
KST = timezone(timedelta(hours=9))      # 시간대가 없는 날짜는 국내 언론사 기준 KST로 본다
_ITEM_TAGS = {"item", "entry"}
_DATE_TAGS = ("pubDate", "date", "updated", "published")
_SUMMARY_TAGS = ("description", "summary", "content")
_TRACKING_PREFIXES = ("utm_",)
_TRACKING_KEYS = {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid"}
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_COLON_OFFSET = re.compile(r"(\s[+-])(\d{2}):(\d{2})$")   # 공백 뒤 오프셋만(ISO 8601은 공백 없음)


class FeedError(ValueError):
    """피드 원문을 XML로 해석할 수 없음."""


def clean_text(raw: str | None) -> str:
    """태그 제거 → HTML 엔티티 해제 → 공백 정리 → NFC."""
    text = html.unescape(_TAG.sub(" ", raw or ""))
    return unicodedata.normalize("NFC", _WS.sub(" ", text).strip())


def canonical_url(url: str) -> str:
    """중복 판정용 URL: scheme/host 소문자, fragment·추적 파라미터 제거. 깨진 URL은 ValueError."""
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith(_TRACKING_PREFIXES) and k.lower() not in _TRACKING_KEYS]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(query), ""))


def _to_datetime(value: str) -> datetime | None:
    try:
        return parsedate_to_datetime(_COLON_OFFSET.sub(r"\1\2\3", value))  # 매경 ' +09:00' 보정
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_date(raw: str | None) -> str | None:
    """RFC 2822 또는 ISO 8601 → UTC ISO 문자열. 시간대가 없으면 KST로 본다. 실패 시 None."""
    if not raw or not raw.strip():
        return None
    dt = _to_datetime(raw.strip())
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    try:
        return dt.astimezone(timezone.utc).isoformat()
    except OverflowError:                  # 0001-01-01+09:00 → UTC 0년: 날짜만 버린다
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(el: ET.Element, names: tuple[str, ...]) -> str:
    """names 순서대로, 로컬 태그명이 일치하는 첫 자식의 텍스트."""
    by_name = {}
    for child in el:
        by_name.setdefault(_local(child.tag), child.text or "")
    return next((by_name[n] for n in names if by_name.get(n)), "")


def _link(el: ET.Element) -> str:
    """RSS는 <link> 텍스트, Atom은 rel이 없거나 alternate인 href를 우선한다."""
    links = [c for c in el if _local(c.tag) == "link"]
    for c in links:
        if c.get("href") and c.get("rel", "alternate") == "alternate":
            return c.get("href", "")
    return next((c.text or c.get("href", "") for c in links if (c.text or c.get("href"))), "")


def _parse_item(el: ET.Element, source: dict, fetched_at: str) -> dict | None:
    title, link = clean_text(_child_text(el, ("title",))), _link(el).strip()
    if not title or not link:
        return None
    return {
        "url": canonical_url(link),
        "title": title,
        "snippet": clean_text(_child_text(el, _SUMMARY_TAGS))[:SNIPPET_MAX],
        "published": parse_date(_child_text(el, _DATE_TAGS)),
        "source_id": source["id"],
        "source_name": source["name"],
        "fetched_at": fetched_at,
    }


def parse_feed(raw: bytes, source: dict, fetched_at: str) -> list[dict]:
    """피드 bytes → 기사 dict 목록. 제목·링크가 없거나 깨진 항목은 건너뛴다."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FeedError(f"피드 XML 해석 실패: {exc}") from exc
    articles = []
    for el in root.iter():
        if _local(el.tag) not in _ITEM_TAGS:
            continue
        try:
            art = _parse_item(el, source, fetched_at)
        except ValueError as exc:                 # 깨진 링크(urlsplit) 등: 이 항목만 건너뜀
            log.warning("%s: 항목 건너뜀 (%s)", source["id"], exc)
            continue
        if art:
            articles.append(art)
    return articles
