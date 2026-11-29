"""이슈 요약 (LLM은 여기서만): ASB /v1/prompts(GPU 락으로 writer·ComfyUI와 직렬화) → 파싱 → 숫자 게이트.

- 키: writer `.env`에서 `ASB_GATEWAY_URL`·`ASB_API_KEY` 두 줄만 읽는다(다른 비밀은 읽지 않음, 값은 로그에 안 남김).
- writer가 제작 중(topic_queue in_progress)이면 요약 자체를 건너뛴다: GPU 경합(VRAM 503) 회피.
- 게이트웨이 keep_alive가 5m라 요약 뒤 Ollama에 keep_alive:0을 보내 모델을 즉시 내린다.
- 원문 요약문이 짧으면(150자 미만) 요약은 1줄만: 짧은 원문에서 3줄을 만들면 내용을 지어낸다(Phase 0 실측).
- 요약·시청자 연결에 원문에 없는 숫자가 하나라도 있으면 그 요약은 버린다(제목·링크만 남김).
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from news_numbers import unsupported_numbers

log = logging.getLogger(__name__)

PROMPT_CHAR_BUDGET = 1200       # ASB /v1/prompts num_ctx 2048 고정 → 입력을 짧게
SHORT_SOURCE_CHARS = 150
SNIPPET_PER_SOURCE = 350
CALL_TIMEOUT_S = 200            # GPU 락 대기 포함
BUDGET_S = 600
ASB_KEYS = ("ASB_GATEWAY_URL", "ASB_API_KEY")
NUMBER_SEPARATOR = " | "        # 줄·출처를 이을 때 공백만 쓰면 앞 줄 끝 숫자와 다음 줄 첫 숫자가 한 값으로 합쳐진다
SYSTEM = (
    "너는 시사 유튜브 채널의 뉴스 리서처다. 주어진 기사 제목과 요약문만 근거로 쓴다.\n"
    "규칙: 원문에 없는 사실·숫자·인물·기관을 만들지 않는다. 정치적으로 중립. 투자 권유 금지. 마크다운 금지.\n"
    "출력 형식(이 형식만):\n{lines}시청자 연결: 이 뉴스가 일반 시청자 생활에 왜 중요한지 한 문장"
)
_EXPORT = re.compile(r"^export\s+")
_LABEL = re.compile(r"^(요약|시청자\s*연결)\s*\d*\s*[:：]\s*(.+)$")

Post = Callable[[str, dict, dict, float], dict]


@dataclass(frozen=True)
class Config:
    asb_url: str
    api_key: str = field(repr=False)
    ollama_url: str = "http://ai-source-builder-ollama-1:11434"
    model: str = "gemma4:12b"


class SummaryRejected(ValueError):
    """요약 결과를 쓸 수 없음(형식 불량·근거 없는 숫자)."""


def load_asb_env(env_path: str | Path) -> dict[str, str]:
    """.env에서 ASB_GATEWAY_URL·ASB_API_KEY 줄만 읽는다."""
    found: dict[str, str] = {}
    for line in Path(env_path).read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        key = _EXPORT.sub("", key).strip()          # `export KEY=...` 형식도 허용
        if sep and key in ASB_KEYS:
            found[key] = value.strip().strip('"').strip("'")
    return found


def http_post(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    return json.loads(body) if body else {}


def _source_text(issue: dict) -> str:
    parts = [issue["title"], *issue.get("titles", [])]
    parts += [f"{s['title']} | {s['snippet']}" for s in issue["sources"]]
    return NUMBER_SEPARATOR.join(parts)


def build_prompt(issue: dict) -> tuple[str, str, int]:
    """(system, user, 요약 줄 수). 입력은 PROMPT_CHAR_BUDGET 안으로 자른다."""
    snippets = [s["snippet"][:SNIPPET_PER_SOURCE] for s in issue["sources"] if s["snippet"]]
    max_lines = 1 if sum(len(s) for s in snippets) < SHORT_SOURCE_CHARS else 3
    body = [f"제목: {issue['title']}"]
    body += [f"[{s['name']}] {s['title']}: {s['snippet'][:SNIPPET_PER_SOURCE]}" for s in issue["sources"]]
    user = "\n".join(body)[:PROMPT_CHAR_BUDGET]
    system = SYSTEM.format(lines="요약: 한 문장\n" * max_lines)
    return system, user, max_lines


def parse_output(text: str, max_lines: int) -> dict | None:
    """'요약: …' 줄들과 '시청자 연결: …' 한 줄을 뽑는다. 형식이 안 맞으면 None."""
    lines, why = [], None
    for raw in text.splitlines():
        line = raw.replace("**", "").strip().lstrip("-•*#> ").strip()
        m = _LABEL.match(line)
        if not m:
            continue
        if m.group(1) == "요약":
            lines.append(m.group(2).strip())
        elif why is None:
            why = m.group(2).strip()
    if not lines or not why:
        return None
    return {"lines": lines[:max_lines], "why": why}


def summarize_issue(issue: dict, post: Post, cfg: Config) -> dict:
    """한 이슈 요약. 형식 불량·근거 없는 숫자면 SummaryRejected."""
    system, user, max_lines = build_prompt(issue)
    reply = post(f"{cfg.asb_url.rstrip('/')}/v1/prompts",
                 {"system": system, "user": user, "model": cfg.model, "temperature": 0.2, "num_predict": 400},
                 {"Authorization": f"Bearer {cfg.api_key}"}, CALL_TIMEOUT_S)
    parsed = parse_output(str(reply.get("prompt", "")), max_lines)
    if parsed is None:
        raise SummaryRejected("요약 형식 불량")
    bad = unsupported_numbers(NUMBER_SEPARATOR.join([*parsed["lines"], parsed["why"]]), _source_text(issue))
    if bad:
        raise SummaryRejected(f"원문에 없는 숫자: {', '.join(bad)}")
    return parsed


def writer_busy(queue_path: str | Path) -> bool:
    """제작 큐에 in_progress가 있으면 writer가 GPU를 쓰는 중으로 본다."""
    p = Path(queue_path)
    if not p.exists():
        return False
    for line in p.read_bytes().decode("utf-8", "replace").splitlines():
        try:
            if json.loads(line).get("status") == "in_progress":
                return True
        except (json.JSONDecodeError, AttributeError):
            continue
    return False


def unload_model(post: Post, cfg: Config) -> None:
    """Ollama에서 요약 모델을 바로 내린다(실패해도 무시: 게이트웨이 keep_alive 5m 뒤 자동 해제)."""
    try:
        post(f"{cfg.ollama_url.rstrip('/')}/api/generate", {"model": cfg.model, "keep_alive": 0}, {}, 30)
    except Exception as exc:  # noqa: BLE001
        log.warning("모델 언로드 실패: %s", type(exc).__name__)


def summarize_all(issues: list[dict], post: Post, cfg: Config, queue_path: str | Path,
                  budget_s: float = BUDGET_S, clock: Callable[[], float] = time.monotonic) -> list[dict]:
    """이슈별 {"cluster_id", "summary"(dict|None), "reason"}. 실패는 이슈 단위로 격리한다."""
    if writer_busy(queue_path):
        return [{"cluster_id": i["cluster_id"], "summary": None, "reason": "작가 작업 중이라 요약 생략"}
                for i in issues]
    start, results = clock(), []
    try:
        for issue in issues:
            if clock() - start > budget_s:
                results.append({"cluster_id": issue["cluster_id"], "summary": None,
                                "reason": f"시간 예산 {budget_s}초 초과"})
                continue
            try:
                results.append({"cluster_id": issue["cluster_id"], "summary": summarize_issue(issue, post, cfg),
                                "reason": ""})
            except SummaryRejected as exc:
                results.append({"cluster_id": issue["cluster_id"], "summary": None, "reason": str(exc)})
            except Exception as exc:  # noqa: BLE001 — ASB 503·타임아웃 등은 이 이슈만 실패
                results.append({"cluster_id": issue["cluster_id"], "summary": None,
                                "reason": f"요약 호출 실패: {type(exc).__name__}"})
    finally:
        unload_model(post, cfg)
    return results
