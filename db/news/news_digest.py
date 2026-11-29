"""뉴스 다이제스트 (cron 진입점): 수집 → 선별 → 요약 → 슬랙 메시지 → hermes send → 발송 기록.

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

import news_collect  # noqa: E402
import news_select  # noqa: E402
import news_store  # noqa: E402
import news_summarize  # noqa: E402

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
HERMES_BIN = "/opt/hermes/.venv/bin/hermes"
SEND_PROFILE = "trend-researcher"
SLACK_TARGET = "slack:C0CNK303QG0"
SEND_TIMEOUT_S = 60
KST = timezone(timedelta(hours=9))
_WEEKDAYS = "월화수목금토일"
_MEDIA = re.compile(r"(media):", re.IGNORECASE)
FOOTER = '대본으로 만들려면 제작 채널에서 `"주제" 대본 써줘`라고 요청해 주세요.'


@dataclass(frozen=True)
class Paths:
    store: Path
    sources: Path
    digests: Path
    corpus: Path
    queue: Path
    writer_env: Path
    lock: Path


def default_paths() -> Paths:
    db = HERE.parent
    return Paths(store=HERE / "articles.jsonl", sources=HERE / "sources.json", digests=HERE / "digests.jsonl",
                 corpus=db / "corpus" / "index.jsonl", queue=db / "topics" / "queue.jsonl",
                 writer_env=db.parent / "profiles" / "writer" / ".env", lock=HERE / ".digest.lock")


# ---- 메시지 ----

def slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _kst_label(now: str) -> str:
    dt = datetime.fromisoformat(now).astimezone(KST)
    half = "오전" if dt.hour < 12 else "오후"
    return f"{dt.month}월 {dt.day}일({_WEEKDAYS[dt.weekday()]}) {half} {dt.hour % 12 or 12}:{dt.minute:02d}"


def _link(source: dict) -> str:
    url = source["url"].replace("|", "%7C").replace(">", "%3E")
    return f"<{url}|{slack_escape(source['name'])}>"


def _format_item(no: int, item: dict) -> list[str]:
    issue, summary = item["issue"], item["summary"]
    lines = [f"*{no}. {slack_escape(issue['title'])}*  · 보도 {len(issue['outlets'])}곳"]
    if summary:
        lines += [f"• {slack_escape(s)}" for s in summary["lines"]]
        lines.append(f"> 왜 중요한가: {slack_escape(summary['why'])}")
    else:
        lines.append(f"_요약 생략: {slack_escape(item['reason'])}_")
    lines.append("출처: " + " · ".join(_link(s) for s in issue["sources"]))
    return lines


def format_message(items: list[dict], now: str) -> str:
    """items: [{"issue", "summary"(dict|None), "reason"}] → 슬랙 mrkdwn 본문."""
    out = [f"*시사 뉴스 다이제스트* · {_kst_label(now)}",
           "_최근 24시간 · 2곳 이상 언론사가 보도한 사건 · 요약은 RSS 요약문 기준_", ""]
    for no, item in enumerate(items, 1):
        out += _format_item(no, item) + [""]
    out.append(FOOTER)
    return neutralize_directives("\n".join(out))


def neutralize_directives(text: str) -> str:
    """hermes send가 지시로 해석하는 문자열을 무력화한다(기사 제목은 외부 입력).

    `MEDIA:<경로>`는 대소문자 무시로 첨부 지시가 되고(gateway/platforms/base.py MEDIA_TAG_CLEANUP_RE),
    `[[as_document]]`·`[[audio_as_voice]]`는 전송 방식 지시다.
    """
    return _MEDIA.sub(lambda m: m.group(1) + " :", text).replace("[[", "[ [")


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


def record_digest(path: Path, digest_id: str, now: str, items: list[dict]) -> None:
    """게시 전 pending 기록(items 포함). 실패하면 예외 → 게시하지 않는다."""
    _append(path, {
        "digest_id": digest_id, "status": "pending", "sent_at": now,
        "items": [{"no": no, "cluster_id": it["issue"]["cluster_id"], "title": it["issue"]["title"],
                   "outlets": it["issue"]["outlets"],
                   "sources": [{"name": s["name"], "url": s["url"]} for s in it["issue"]["sources"]],
                   "summary": it["summary"]} for no, it in enumerate(items, 1)],
    })


def mark_digest(path: Path, digest_id: str, status: str) -> None:
    """pending 뒤에 최종 상태(sent/failed)를 덧붙인다. 실패해도 경고만: pending은 '보낸 것'으로 취급된다."""
    try:
        _append(path, {"digest_id": digest_id, "status": status})
    except OSError as exc:
        log.warning("발송 상태(%s) 기록 실패: %s", status, type(exc).__name__)


def publish(paths: Paths, now: str, items: list[dict], message: str, send: Callable) -> None:
    """pending 기록 → 게시 → sent/failed. 타임아웃은 게시 여부를 알 수 없으므로 pending을 남긴다."""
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


# ---- 파이프라인 ----

def _config(paths: Paths) -> news_summarize.Config | None:
    try:
        env = news_summarize.load_asb_env(paths.writer_env)
    except OSError:
        return None
    if not env.get("ASB_GATEWAY_URL") or not env.get("ASB_API_KEY"):
        return None
    return news_summarize.Config(asb_url=env["ASB_GATEWAY_URL"], api_key=env["ASB_API_KEY"])


def _summaries(issues: list[dict], paths: Paths, summarize: Callable) -> list[dict]:
    cfg = _config(paths)
    if cfg is None:
        return [{"cluster_id": i["cluster_id"], "summary": None, "reason": "ASB 설정 없음"} for i in issues]
    return summarize(issues, cfg, paths.queue)


def _pipeline(paths: Paths, now: str, collect: Callable, select: Callable, summarize: Callable,
              send: Callable, dry_run: bool) -> dict:
    collected = collect(paths.store, paths.sources, now)
    issues = select(paths, now)
    if not issues:
        return {"sent": False, "reason": "기준을 넘는 새 이슈 없음", "collect": collected}
    by_id = {r["cluster_id"]: r for r in _summaries(issues, paths, summarize)}
    items = [{"issue": i, "summary": by_id[i["cluster_id"]]["summary"], "reason": by_id[i["cluster_id"]]["reason"]}
             for i in issues]
    message = format_message(items, now)
    if dry_run:
        return {"sent": False, "dry_run": True, "message": message, "collect": collected}
    publish(paths, now, items, message, send)
    return {"sent": True, "items": len(items), "summarized": sum(1 for i in items if i["summary"]),
            "collect": collected}


def run_digest(paths: Paths, now: str, collect: Callable, select: Callable, summarize: Callable,
               send: Callable, dry_run: bool = False) -> dict:
    """다이제스트 1회. 다른 실행 중이면 건너뛰고, 실패하면 짧은 실패 알림을 보낸다."""
    paths.lock.parent.mkdir(parents=True, exist_ok=True)
    with open(paths.lock, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"sent": False, "reason": "다른 다이제스트가 실행 중"}
        try:
            return _pipeline(paths, now, collect, select, summarize, send, dry_run)
        except Exception as exc:  # noqa: BLE001 — cron 진입점: 어떤 실패든 알리고 끝낸다
            error = f"{type(exc).__name__}: {str(exc)[:150]}"
            log.error("다이제스트 실패: %s", error)
            if not dry_run:
                try:
                    send(f"[뉴스 다이제스트 실패] {error}")
                except Exception:  # noqa: BLE001
                    log.error("실패 알림도 보내지 못함")
            return {"sent": False, "error": error}


# ---- 기본 배선 ----

def _default_collect(store: Path, sources: Path, now: str) -> dict:
    return news_collect.run(store, sources, news_collect.http_get, now)


def _default_select(paths: Paths, now: str) -> list[dict]:
    return news_select.select(
        news_store.load(paths.store), now,
        covered_titles=news_select.covered_titles(paths.corpus, paths.queue),
        sent_cluster_ids=news_select.recent_sent_cluster_ids(paths.digests, now))


def _default_summarize(issues: list[dict], cfg: news_summarize.Config, queue_path: Path) -> list[dict]:
    return news_summarize.summarize_all(issues, news_summarize.http_post, cfg, queue_path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="시사베테랑 뉴스 다이제스트")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("--dry-run", action="store_true")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    now = datetime.now(timezone.utc).isoformat()
    res = run_digest(default_paths(), now, collect=_default_collect, select=_default_select,
                     summarize=_default_summarize, send=hermes_send, dry_run=args.dry_run)
    if args.dry_run and "message" in res:
        print(res.pop("message"))
    print(json.dumps(res, ensure_ascii=False))
    return 1 if "error" in res else 0


if __name__ == "__main__":
    raise SystemExit(main())
