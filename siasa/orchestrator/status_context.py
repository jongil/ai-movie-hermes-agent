"""상태 질문 자동 조회 — pre_llm_call 훅이 큐·폴더·최근 cron 결과를 직접 읽어 컨텍스트로 넣는다.

배경: SOUL "거짓 완료 금지" 검증(2026-11-29)에서 디렉터(gemma4)가 확인 명령을 실행하지 않고
"확인 결과 pending입니다", "등록했습니다"라고 지어내는 경우가 남았다(샌드박스 4건, 실제 Slack 2건).
프롬프트 규칙만으로는 "답하기 전에 확인"을 강제하지 못하므로, 상태 질문이면 훅이 결정론적으로
실제 상태를 조회해 `[시스템]` 컨텍스트로 준다.

읽기 전용: 아무것도 쓰지 않는다. 판정이 넉넉해도(상태 질문이 아닌데 주입) 비용은 토큰뿐이다.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

_STATUS = re.compile(
    r"(진행|상태|현황|어디까지|얼마나|어느\s*정도|어디|위치|결과|파일|"
    r"됐|되었|졌|되가|되어\s*가|돼\s*가|나왔|나왓|끝났|완료|"
    r"이슈|문제|오류|에러|실패|큐|목록|"
    r"잇|있나|언제|몇\s*개|남았|성공|올라|대기|끝나|완성|아직|"
    r"되고\s*있|돌아가|체크|확인|상황|어떻게\s*돼|"
    r"하고\s*있|중이|멈|시작|살아\s*있)"
)
_MAX_ROWS = 8
_MAX_CRON_SCAN = 8
_MAX_ERROR_CHARS = 160
_KST = timezone(timedelta(hours=9))
_STATUS_MEANING = ("상태 뜻: pending=대기(아직 시작 전, cron이 15분마다 처리), in_progress=제작 중, "
                   "done=완료, error=실패(재시도 한도 도달, 자동으로 다시 하지 않음).")


def is_status_question(msg: str) -> bool:
    return bool(_STATUS.search(msg or ""))


def episode_dir(home: Path, topic: str) -> Path:
    """produce_episode._default_workspace와 같은 폴더명 규칙(테스트로 드리프트 감시)."""
    slug = "".join(c if c.isalnum() else "_" for c in topic)[:40] or "episode"
    return Path(home) / "workspace" / "episodes" / slug


def _queue_rows(home: Path) -> list[dict]:
    path = Path(home) / "db" / "topics" / "queue.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            rows.append(rec)
    return rows


def _row_line(home: Path, rec: dict) -> str:
    topic = str(rec.get("topic") or "")
    status = str(rec.get("status", "?"))
    if status == "error" and rec.get("attempts"):
        status = f"error(시도 {rec.get('attempts')}회)"
    script = episode_dir(home, topic) / "대본.txt"
    file_state = f"대본: {script}" if script.is_file() else "대본 파일 없음"
    return f"- id={rec.get('id')} · {status} · {topic} · {file_state}"


def _to_kst(run_time: str) -> str:
    try:
        utc = datetime.strptime(run_time.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return run_time.strip() + " (UTC)"
    return utc.astimezone(_KST).strftime("%Y-%m-%d %H:%M KST")


def _recent_cron_files(home: Path) -> list[Path]:
    base = Path(home) / "cron" / "output"
    if not base.is_dir():
        return []
    files = []
    for job in base.iterdir():
        if not job.is_dir():
            continue
        with os.scandir(job) as it:
            names = sorted((e.name for e in it if e.name.endswith(".md")), reverse=True)
        files += [job / n for n in names[:_MAX_CRON_SCAN]]
    return sorted(files, key=lambda p: p.name, reverse=True)[:_MAX_CRON_SCAN]


def _summarize_error(line: str) -> str:
    """'gateway HTTP 503: {"error":{"code":..,"message":"..: Traceback..'를 한 줄 요약으로."""
    code = re.search(r'"code"\s*:\s*"([^"]+)"', line)
    msg = re.search(r'"message"\s*:\s*"(.*?)(?::\s*Traceback|\\n|"|$)', line)
    if code or msg:
        prefix = line.split("{", 1)[0].strip().rstrip(":")
        detail = f"{code.group(1) if code else ''}: {msg.group(1) if msg else ''}".strip(": ")
        line = f"{prefix} {detail}".strip()
    line = line.split("Traceback", 1)[0].rstrip(" :")
    return line[:_MAX_ERROR_CHARS]


def _parse_cron(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    run = re.search(r"\*\*Run Time:\*\*\s*(.+)", text)
    status = re.search(r"\*\*Status:\*\*\s*(.+)", text)
    error = re.search(r"^ERROR:\s*(.+)$", text, re.M)
    return {"time": _to_kst(run.group(1)) if run else path.stem,
            "status": status.group(1).strip() if status else "?",
            "error": _summarize_error(error.group(1).strip()) if error else ""}


def _cron_lines(home: Path) -> list[str]:
    runs = []
    for path in _recent_cron_files(home):
        try:
            runs.append(_parse_cron(path))
        except OSError:
            continue
    if not runs:
        return []
    lines = [f"최근 cron 실행: {runs[0]['time']} · {runs[0]['status']}"]
    failed = next((r for r in runs if "failed" in r["status"]), None)
    if failed:
        lines.append(f"최근 제작 실패: {failed['time']} · {failed['error'] or failed['status']}")
    return lines


def build_status_context(home: Path) -> str:
    rows = _queue_rows(home)
    head = ("[시스템] 제작 상태 실시간 조회(훅이 이번 턴에 직접 읽음). 진행 상황·결과·파일 위치를 답할 때는 "
            "이 정보만 근거로 쓰고, 여기 없는 진행 단계(검증 중, n% 진행 등)를 지어내지 말 것. "
            "사용자가 상태를 묻지 않았다면 언급하지 않아도 된다.")
    if not rows:
        body = ["- 제작 큐가 비어 있다."]
    else:
        newest = _newest_first(rows)[:_MAX_ROWS]
        body = [_row_line(home, r) for r in newest]
    return "\n".join([head, *body, *_pending_warning(rows), *_cron_lines(home), _STATUS_MEANING])


def _newest_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: r.get("id", 0) if isinstance(r.get("id"), int) else 0, reverse=True)


def _pending_warning(rows: list[dict]) -> list[str]:
    """pending 정보를 받고도 "공정에 들어갔습니다"라고 답한 사례(재측정 2/5) 때문에 따로 못박는다."""
    ids = [str(r.get("id")) for r in _newest_first(rows) if r.get("status") == "pending"]
    if not ids:
        return []
    shown = ", ".join(ids[:_MAX_ROWS]) + (f" 외 {len(ids) - _MAX_ROWS}건" if len(ids) > _MAX_ROWS else "")
    return [f"주의: pending 항목(id={shown})은 아직 시작 전이다. cron이 집어 가기 전까지 이 항목들은 "
            f"제작이 시작되지 않았으므로 '제작이 시작됐다', '진행 중', '공정에 들어갔다'고 말하지 말 것 "
            f"(in_progress 항목은 이 주의에 해당하지 않는다)."]


def status_payload(payload, home: Path) -> str:
    """상태 질문이면 {"context": ...} JSON, 아니면 "". 어떤 입력에도 예외를 내지 않는다."""
    try:
        from slack_script_enqueue_hook import _strip_sender  # 지연 import (순환 방지)

        extra = payload.get("extra") if isinstance(payload, dict) else None
        if not isinstance(extra, dict):
            return ""
        msg = _strip_sender(extra.get("user_message"))
        if not msg or not is_status_question(msg):
            return ""
        return json.dumps({"context": build_status_context(Path(home))}, ensure_ascii=False)
    except Exception:
        return ""
