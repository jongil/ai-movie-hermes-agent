"""뉴스 다이제스트 (cron 진입점): 수집 → 분야별 선별 → 인기 신호 → 슬랙 메시지 → hermes send → 발송 기록 → 본문 보관.

- 분야(경제·부동산·정책·노후·AI·일자리)마다 후보 CANDIDATES_PER_FIELD건을 뽑고, 인기 점수(보도 언론사 수·한경 많이 본
  뉴스 순위·뉴스 채널 유튜브 조회/댓글)로 다시 정렬해 SHOW_PER_FIELD건을 올린다(2026-11-30 결정).
  인기 신호를 못 모으면 선별 순서 그대로 올린다. 슬랙에는 인기 **수치**만 올린다(영상 제목·채널명 등 외부 텍스트 제외).
- 게시가 확실히 성공한 회차만 선정 기사 본문을 내부 보관한다(news_archive, 외부 공유 금지). 보관 실패는 게시 결과를
  바꾸지 않고 결과 JSON에만 남긴다. 타임아웃(pending) 회차는 보관하지 않는다.
- LLM 요약은 넣지 않는다: 사건 제목·보도 언론사 수·언론사별 링크만 올린다(2026-11-29 결정).
  요약의 숫자 게이트가 독립 리뷰 4회 연속 우회됨(자유 문장에서 한국어 숫자 표현을 빠짐없이 찾는 문제) →
  숫자 자리표시(LLM은 숫자를 쓰지 않고 코드가 원문 숫자를 채움) 설계로 다시 붙인다. 이전 작업은 wip 브랜치에 보존.

- 게시는 `hermes -p trend-researcher send --to slack:<뉴스 채널>`로 한다(Phase 0 검증, 토큰 노출 없음).
- 발송 기록(digests.jsonl)은 게시 **전에** `pending`을 남기고, 성공하면 `sent`, 확실히 실패하면 `failed`를 덧붙인다.
  게시가 타임아웃이면 실제로 올라갔을 수 있으니 `pending`을 그대로 둔다(= 보낸 것으로 쳐서 중복 게시 방지).
  `failed` 회차의 사건은 다음 회차에 다시 후보가 된다. pending 기록에 실패하면 게시하지 않는다.
- 실패하면 채널에 짧은 실패 알림을 보낸다(조용한 실패 방지). 동시 실행은 flock으로 막는다.
- cron job은 deliver=local로 등록한다: stdout(JSON 한 줄)은 cron 출력 기록으로만 남고 슬랙에 가지 않는다.

CLI:
    python3 news_digest.py run             # 실제 게시
    python3 news_digest.py run --dry-run   # 게시 없이 메시지만 출력
"""
from __future__ import annotations

import argparse
import fcntl
import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import news_archive  # noqa: E402
import news_collect  # noqa: E402
import news_popularity  # noqa: E402
import news_select  # noqa: E402
import news_store  # noqa: E402

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
HERMES_BIN = "/opt/hermes/.venv/bin/hermes"
SEND_PROFILE = "trend-researcher"
SLACK_TARGET = "slack:C0CNK303QG0"
SEND_TIMEOUT_S = 60
KST = timezone(timedelta(hours=9))
_WEEKDAYS = "월화수목금토일"
_MEDIA = re.compile(r"(media):", re.IGNORECASE)
_URL_UNSAFE = re.compile(r"[\s|<>\[\]`*~]")
FOOTER = '대본으로 만들려면 제작 채널에서 `"주제" 대본 써줘`라고 요청해 주세요.'
CANDIDATES_PER_FIELD = 10     # 분야별 인기 재정렬 후보 수
SHOW_PER_FIELD = 5            # 분야별 게시 수
TITLE_MAX_CHARS = 200
COUNT_CAP = 10 ** 12          # 조회·댓글 표시 상한(거대한 정수의 문자열 변환 오류 방지)
SLACK_MAX_CHARS = 38_000      # hermes 슬랙 어댑터 상한 39,000(넘으면 잘림) → 넘기 전에 실패로 처리


@dataclass(frozen=True)
class Paths:
    store: Path
    sources: Path
    digests: Path
    corpus: Path
    queue: Path
    lock: Path
    usage: Path = news_popularity.USAGE_PATH          # 유튜브 API 일일 사용량 장부
    archive: Path = news_archive.ARCHIVE_DIR          # 본문 보관 루트(내부 전용)


def default_paths() -> Paths:
    db = HERE.parent
    return Paths(store=HERE / "articles.jsonl", sources=HERE / "sources.json", digests=HERE / "digests.jsonl",
                 corpus=db / "corpus" / "index.jsonl", queue=db / "topics" / "queue.jsonl",
                 lock=HERE / ".digest.lock", usage=news_popularity.USAGE_PATH, archive=news_archive.ARCHIVE_DIR)


# ---- 메시지 ----

def slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _kst_label(now: str) -> str:
    dt = datetime.fromisoformat(now).astimezone(KST)
    half = "오전" if dt.hour < 12 else "오후"
    return f"{dt.month}월 {dt.day}일({_WEEKDAYS[dt.weekday()]}) {half} {dt.hour % 12 or 12}:{dt.minute:02d}"


def _link(source: dict) -> str:
    """슬랙 링크 `<url|이름>`. URL 안의 공백류·`|`·`<`·`>`·`[`·`]`·마크다운 기호는 바이트 단위로 퍼센트 인코딩
    (링크가 끊기거나 hermes 마크다운 변환에 걸리지 않게. quote는 `~`를 인코딩하지 않아 직접 한다)."""
    url = _URL_UNSAFE.sub(lambda m: "".join(f"%{b:02X}" for b in m.group(0).encode("utf-8")), source["url"])
    return f"<{url}|{slack_escape(source['name'])}>"


# 제목(외부 입력)이 슬랙에서 링크·멘션·서식이 되지 않게: 마크다운 기호는 전각으로 바꿔 읽을 수 있게 두고,
# 스킴(://)과 도메인 모양의 점은 전각으로 바꿔 자동 링크를 막는다(출처 링크는 허용 목록을 거친 것만 나가야 한다).
_TITLE_FULLWIDTH = str.maketrans({"[": "［", "]": "］", "(": "（", ")": "）", "*": "＊", "_": "＿",
                                  "`": "｀", "~": "～", "@": "＠"})
_SCHEME = re.compile(r":(?=//)")   # 스킴 앞 경계를 따지지 않는다(한글·숫자 뒤에 붙은 http://도 잡게)
_DOMAIN_DOT = re.compile(r"(?i)(?<=[^\s.])\.(?=[a-z]{2,})")   # 한글·전각 뒤 도메인도


def _plain(text: str) -> str:
    """외부 텍스트 한 줄을 슬랙에서 링크·멘션·서식이 되지 않는 평문으로(제목·실패 알림 공통)."""
    text = re.sub(r"\s+", " ", news_archive._CONTROL.sub("", str(text))).strip()
    return _DOMAIN_DOT.sub("．", _SCHEME.sub("：", text)).translate(_TITLE_FULLWIDTH)


def _title(issue: dict) -> str:
    title = _plain(issue.get("title", ""))
    return title if len(title) <= TITLE_MAX_CHARS else title[:TITLE_MAX_CHARS] + "…"


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _popularity_text(pop) -> str:
    """인기 수치만(조회·댓글·한경 순위). 신호가 없으면 빈 문자열."""
    if not isinstance(pop, dict):
        return ""
    parts = []
    yt = pop.get("youtube")
    if isinstance(yt, dict):
        views, comments = _int(yt.get("views")), _int(yt.get("comments"))
        if views is not None:
            parts.append(f"유튜브 조회 {views:,}")
        if comments is not None:
            parts.append(f"댓글 {comments:,}")
    rank = _int(pop.get("hankyung_rank"))
    if rank:
        parts.append(f"한경 많이 본 {rank}위")
    return " · ".join(parts)


def _format_item(no: int, issue: dict) -> list[str]:
    lines = [f"**{no}. {slack_escape(_title(issue))}**  · 보도 {len(issue['outlets'])}곳"]
    pop = _popularity_text(issue.get("popularity"))
    if pop:
        lines.append(f"인기: {pop}")
    links = [_link(src) for src in issue.get("sources") or []
             if isinstance(src, dict) and isinstance(src.get("url"), str)
             and news_archive.is_allowed_article_url(src["url"])]
    lines.append("출처: " + (" · ".join(links) if links else "링크 없음"))
    return lines


def _rules_line() -> str:
    """선별 기준 안내(news_select 설정에서 만든다 → 기준이 바뀌어도 문구가 맞다)."""
    base = f"최근 {news_select.DEFAULT_HOURS}시간 · {news_select.MIN_OUTLETS}곳 이상 언론사가 보도"
    extra = [f"{f}: {news_select.HOURS_BY_FIELD.get(f, news_select.DEFAULT_HOURS)}시간·"
             f"{news_select.MIN_OUTLETS_BY_FIELD.get(f, news_select.MIN_OUTLETS)}곳 이상"
             for f in news_select.FIELD_KEYWORDS
             if f in news_select.HOURS_BY_FIELD or f in news_select.MIN_OUTLETS_BY_FIELD]
    rules = base + (f"({', '.join(extra)})" if extra else "")
    return f"_분야별 인기 순 최대 {SHOW_PER_FIELD}건 · {rules} · 자세한 내용은 기사 링크에서_"


def format_message(picked: dict[str, list[dict]], now: str) -> str:
    """picked: {분야: [이슈]} → hermes send 입력(마크다운). 분야는 news_select.FIELD_KEYWORDS 순서로 모두 표시한다.

    hermes 슬랙 어댑터(gateway/platforms/slack.py format_message)가 마크다운을 mrkdwn으로 바꾼다:
    `**굵게**`→`*굵게*`, 한 겹 `*x*`→기울임, `[글자](url)`→링크. 그래서 굵게는 `**`로 쓰고,
    제목 안의 마크다운 기호는 _title에서 전각으로 바꾼다.
    """
    out = [f"**시사 뉴스 다이제스트** · {_kst_label(now)}", _rules_line()]
    for field in news_select.FIELD_KEYWORDS:
        out += ["", f"**【{field}】**"]
        issues = picked.get(field) or []
        if not issues:
            out.append("_새 사건 없음_")
        for no, issue in enumerate(issues, 1):
            out += ([""] if no > 1 else []) + _format_item(no, issue)
    out += ["", FOOTER]
    return neutralize_directives("\n".join(out))


def neutralize_directives(text: str) -> str:
    """hermes send가 지시로 해석하는 문자열을 무력화한다(기사 제목은 외부 입력).

    `MEDIA:<경로>`는 대소문자 무시로 첨부 지시가 되고(gateway/platforms/base.py MEDIA_TAG_CLEANUP_RE),
    `[[as_document]]`·`[[audio_as_voice]]`는 전송 방식 지시다.
    """
    text = _MEDIA.sub(lambda m: m.group(1) + " :", text)
    while "[[" in text:                       # `[[[as_document]]`처럼 겹친 대괄호도 끝까지 깬다
        text = text.replace("[[", "[ [")
    return text


# ---- 발송·기록 ----

def hermes_send(text: str, runner: Callable = subprocess.run) -> None:
    """trend-researcher 봇으로 뉴스 채널에 게시. 실패하면 RuntimeError."""
    cmd = [HERMES_BIN, "-p", SEND_PROFILE, "send", "--to", SLACK_TARGET, "--quiet", "--file", "-"]
    res = runner(cmd, input=text, text=True, capture_output=True, timeout=SEND_TIMEOUT_S)
    if res.returncode != 0:
        raise RuntimeError(f"hermes send exit {res.returncode}: {(res.stderr or '').strip()[:120]}")


def _append(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def digest_id_for(now: str) -> str:
    return datetime.fromisoformat(now).astimezone(KST).strftime("%Y%m%d-%H%M%S")


def _popularity_record(pop) -> dict | None:
    """기록용 인기 수치(외부 텍스트 제외). 나중에 trend-researcher가 기사 찾을 때 쓴다."""
    if not isinstance(pop, dict):
        return None
    yt = pop.get("youtube") if isinstance(pop.get("youtube"), dict) else {}
    return {"score": pop.get("score"), "hankyung_rank": _int(pop.get("hankyung_rank")),
            "youtube_views": _int(yt.get("views")), "youtube_comments": _int(yt.get("comments"))}


def record_digest(path: Path, digest_id: str, now: str, items: list[dict]) -> None:
    """게시 전 pending 기록(items: 평평한 목록, 분야 포함). 실패하면 예외 → 게시하지 않는다."""
    _append(path, {
        "digest_id": digest_id, "status": "pending", "sent_at": now,
        "items": [{"no": no, "field": it.get("field"), "cluster_id": it["issue"]["cluster_id"],
                   "title": news_archive._CONTROL.sub("", str(it["issue"]["title"])),   # 읽는 에이전트에 보이지 않는 문자 차단
                   "outlets": it["issue"]["outlets"],
                   "sources": [{"name": s["name"], "url": s["url"]} for s in it["issue"]["sources"]
                               if isinstance(s.get("url"), str) and news_archive.is_allowed_article_url(s["url"])],
                   "popularity": _popularity_record(it["issue"].get("popularity"))}
                  for no, it in enumerate(items, 1)],
    })


def mark_digest(path: Path, digest_id: str, status: str) -> None:
    """pending 뒤에 최종 상태(sent/failed)를 덧붙인다. 실패해도 경고만: pending은 '보낸 것'으로 취급된다."""
    try:
        _append(path, {"digest_id": digest_id, "status": status})
    except OSError as exc:
        log.warning("발송 상태(%s) 기록 실패: %s", status, type(exc).__name__)


def publish(paths: Paths, now: str, items: list[dict], message: str, send: Callable) -> str:
    """pending 기록 → 게시 → sent/failed. 타임아웃은 게시 여부를 알 수 없으므로 pending을 남긴다. digest_id 반환."""
    digest_id = digest_id_for(now)
    record_digest(paths.digests, digest_id, now, items)
    try:
        send(message)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"게시 여부 불확실(hermes send {SEND_TIMEOUT_S}초 타임아웃), "
                           f"중복 방지를 위해 pending 유지: {digest_id}") from exc
    except Exception:
        mark_digest(paths.digests, digest_id, "failed")
        raise
    mark_digest(paths.digests, digest_id, "sent")
    return digest_id


# ---- 파이프라인 ----

def _source_count(sources: Path) -> int | None:
    try:
        data = json.loads(sources.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return len(data) if isinstance(data, list) else None


def check_collect(collected: dict, sources: Path) -> None:
    """수집이 건너뛰어졌거나 소스 절반 이상이 실패하면 예외(→ 실패 알림). 일부 실패는 결과 JSON에만 남긴다.

    collect는 소스별 실패를 errors로 격리하고 예외를 내지 않으므로, 여기서 보지 않으면
    전부 실패해도 '새 이슈 없음'으로 조용히 끝난다.
    """
    if "skipped" in collected:
        raise RuntimeError(f"수집 건너뜀: {collected['skipped']}")
    errors = collected.get("errors") or {}
    if not errors:
        return
    total = _source_count(sources)
    if total is None or len(errors) * 2 >= total:
        names = ", ".join(sorted(errors))
        raise RuntimeError(f"수집 실패 {len(errors)}/{total if total is not None else '?'}곳: {names}"[:150])


def _clean_signals(got) -> dict:
    """신호 형태 정규화: 순위는 1~1000 정수만, 유튜브는 dict이고 조회·댓글은 음이 아닌 정수(아니면 0)."""
    data: dict = {"ranking": {}, "youtube": {}}
    if not isinstance(got, dict):
        return data
    ranking, youtube = got.get("ranking"), got.get("youtube")
    if isinstance(ranking, dict):
        data["ranking"] = {k: v for k, v in ranking.items()
                           if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 1000}
    if isinstance(youtube, dict):
        data["youtube"] = {k: {**v, "views": min(_int(v.get("views")) or 0, COUNT_CAP),
                               "comments": min(_int(v.get("comments")) or 0, COUNT_CAP),
                               "videos": v.get("videos") if isinstance(v.get("videos"), list) else []}
                           for k, v in youtube.items() if isinstance(v, dict)}
    return data


def _with_popularity(paths: Paths, picked: dict, now: str, signals: Callable | None) -> tuple[dict, dict]:
    """인기 신호로 분야별 재정렬해 SHOW_PER_FIELD건만 남긴다. 신호 수집이 실패하면 선별 순서 그대로."""
    data: dict = {"ranking": {}, "youtube": {}}
    if signals is not None:
        try:
            data = _clean_signals(signals(paths, [i for issues in picked.values() for i in issues], now))
        except Exception as exc:  # noqa: BLE001 — 인기 신호는 선택 사항
            log.warning("인기 신호 건너뜀: %s", type(exc).__name__)
    try:
        ranked = news_popularity.apply_popularity(picked, data, SHOW_PER_FIELD)
    except Exception as exc:  # noqa: BLE001 — 재정렬 실패면 선별 순서 그대로
        log.warning("인기 재정렬 실패, 선별 순서 사용: %s", type(exc).__name__)
        data = {"ranking": {}, "youtube": {}}
        ranked = news_popularity.apply_popularity(picked, data, SHOW_PER_FIELD)
    counts = {"ranking": len(data.get("ranking") or {}), "youtube": len(data.get("youtube") or {})}
    return ranked, counts


def _archive(paths: Paths, ranked: dict, digest_id: str, now: str, archive: Callable | None) -> dict | None:
    """게시 후 본문 보관. 실패해도 게시 결과를 바꾸지 않는다(결과 JSON에만 남김)."""
    if archive is None:
        return None
    try:
        result = archive(paths, ranked, digest_id, now)
        if isinstance(result, dict) and "error" in result:   # 외부 텍스트가 결과 JSON에 링크 형태로 남지 않게
            result = {**result, "error": _plain(str(result["error"]))[:200]}
        return result
    except Exception as exc:  # noqa: BLE001
        log.warning("본문 보관 실패: %s", type(exc).__name__)
        return {"error": type(exc).__name__, "added": 0}   # 외부 텍스트(URL 등)는 결과 JSON에 남기지 않는다


def _pipeline(paths: Paths, now: str, collect: Callable, select: Callable, send: Callable, dry_run: bool,
              signals: Callable | None = None, archive: Callable | None = None) -> dict:
    collected = collect(paths.store, paths.sources, now)
    check_collect(collected, paths.sources)
    raw = select(paths, now) or {}
    picked = {f: list(raw.get(f) or []) for f in news_select.FIELD_KEYWORDS}   # 분야 외 키는 무시
    if not any(picked.values()):
        return {"sent": False, "reason": "기준을 넘는 새 이슈 없음", "collect": collected}
    ranked, counts = _with_popularity(paths, picked, now, signals)
    items = [{"field": f, "issue": i} for f in news_select.FIELD_KEYWORDS for i in ranked.get(f) or []]
    message = format_message(ranked, now)
    if len(message) > SLACK_MAX_CHARS:
        raise RuntimeError(f"메시지 길이 {len(message)}자가 상한 {SLACK_MAX_CHARS}자를 넘음")
    if dry_run:
        return {"sent": False, "dry_run": True, "message": message, "collect": collected, "signals": counts}
    digest_id = publish(paths, now, items, message, send)
    result = {"sent": True, "items": len(items), "collect": collected, "signals": counts}
    archived = _archive(paths, ranked, digest_id, now, archive)
    return result if archived is None else {**result, "archive": archived}


def run_digest(paths: Paths, now: str, collect: Callable, select: Callable, send: Callable,
               dry_run: bool = False, signals: Callable | None = None, archive: Callable | None = None) -> dict:
    """다이제스트 1회. 다른 실행 중이면 건너뛰고, 실패하면 짧은 실패 알림을 보낸다."""
    paths.lock.parent.mkdir(parents=True, exist_ok=True)
    with open(paths.lock, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"sent": False, "reason": "다른 다이제스트가 실행 중"}
        try:
            return _pipeline(paths, now, collect, select, send, dry_run, signals, archive)
        except Exception as exc:  # noqa: BLE001 — cron 진입점: 어떤 실패든 알리고 끝낸다
            error = _plain(f"{type(exc).__name__}: {str(exc)[:150]}")   # 알림·로그·결과 JSON 모두 평문
            log.error("다이제스트 실패: %s", error)
            if not dry_run:
                try:
                    send(neutralize_directives(slack_escape(f"[뉴스 다이제스트 실패] {_plain(error)}")))
                except Exception:  # noqa: BLE001
                    log.error("실패 알림도 보내지 못함")
            return {"sent": False, "error": error}


# ---- 기본 배선 ----

def _default_collect(store: Path, sources: Path, now: str) -> dict:
    return news_collect.run(store, sources, news_collect.http_get, now)


def _default_select(paths: Paths, now: str) -> dict[str, list[dict]]:
    return news_select.select_by_field(
        news_store.load(paths.store), now,
        covered_titles=news_select.covered_titles(paths.corpus, paths.queue),
        sent_cluster_ids=news_select.recent_sent_cluster_ids(paths.digests, now),
        per_field=CANDIDATES_PER_FIELD)


def _default_signals(paths: Paths, issues: list[dict], now: str) -> dict:
    return news_popularity.collect_signals(issues, now, api_key=news_popularity.load_api_key(),
                                           usage_path=paths.usage)


def _default_archive(paths: Paths, picked: dict, digest_id: str, now: str) -> dict:
    return news_archive.archive(picked, digest_id, now, root=paths.archive)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="시사베테랑 뉴스 다이제스트")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("--dry-run", action="store_true")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    now = datetime.now(timezone.utc).isoformat()
    res = run_digest(default_paths(), now, collect=_default_collect, select=_default_select,
                     send=hermes_send, dry_run=args.dry_run, signals=_default_signals, archive=_default_archive)
    if args.dry_run and "message" in res:
        print(res.pop("message"))
    print(json.dumps(res, ensure_ascii=False))
    return 1 if "error" in res else 0


if __name__ == "__main__":
    raise SystemExit(main())
