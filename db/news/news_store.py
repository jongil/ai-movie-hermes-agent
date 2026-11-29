"""기사 저장소 (jsonl). SQLite는 쓰지 않는다(fuse-t 마운트·운영 중 잠금 위험).

쓰기는 임시 파일 + os.replace로 원자적으로 한다. 문자열은 NFC로 맞춘다(fuse-t NFD 함정).
"""
from __future__ import annotations

import json
import logging
import os
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)


def _nfc(value):
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {k: _nfc(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_nfc(v) for v in value]
    return value


def _is_timestamp(value) -> bool:
    """tz가 붙은 ISO 시각이고 UTC로 바꿀 수 있는지(0001년·naive 시각 거부)."""
    if not isinstance(value, str):
        return False
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            return False
        dt.astimezone(timezone.utc)        # 0001-01-01+09:00 → UTC 0년이면 OverflowError
    except (ValueError, OverflowError, OSError):
        return False
    return True


def _validated(rec) -> dict | None:
    """저장 레코드 형태 검사: dict + id·url·title 문자열 + fetched_at 시각. published가 깨졌으면 None으로."""
    if not (isinstance(rec, dict) and all(isinstance(rec.get(k), str) and rec[k] for k in ("id", "url", "title"))
            and _is_timestamp(rec.get("fetched_at"))):
        return None
    if rec.get("published") is not None and not _is_timestamp(rec["published"]):
        return {**rec, "published": None}
    return rec


def load(path: str | Path) -> list[dict]:
    """jsonl 읽기. 깨진 줄(문법·형태·UTF-8)은 경고만 남기고 건너뛴다(한 줄 손상으로 이후 수집이 영구 실패하지 않게)."""
    p = Path(path)
    if not p.exists():
        return []
    records = []
    for no, line in enumerate(p.read_bytes().decode("utf-8", "replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = _validated(json.loads(line))
        except json.JSONDecodeError:
            rec = None
        if rec is None:
            log.warning("%s:%d 깨진 줄 건너뜀", p.name, no)
            continue
        records.append(_nfc(rec))
    return records


def save_all(records: list[dict], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(_nfc(rec), ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)


def merge(existing: list[dict], incoming: list[dict]) -> tuple[list[dict], list[dict]]:
    """URL 기준 중복 제거 병합. (병합 결과, 새로 추가된 기사) — 입력은 바꾸지 않는다."""
    seen = {r["url"] for r in existing}
    added = []
    for rec in incoming:
        if rec["url"] not in seen:
            seen.add(rec["url"])
            added.append(rec)
    return [*existing, *added], added


def prune(records: list[dict], now: str, days: int) -> list[dict]:
    """fetched_at 기준 보존 기간(days)이 지난 기사를 뺀 새 목록."""
    cutoff = datetime.fromisoformat(now) - timedelta(days=days)
    return [r for r in records if datetime.fromisoformat(r["fetched_at"]) >= cutoff]
