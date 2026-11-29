"""consult_guard 플러그인 — 협의 결과 날조 고지.

세션별로 협의한 프로필을 모은다(pre_llm_call: history 재구성, post_tool_call: 이번 턴 성공 호출).
transform_llm_output에서 답변이 기록에 없는 협의를 주장하면 고지 한 줄을 덧붙인다.
답변을 지우거나 고쳐 쓰지 않는다. 어떤 예외도 밖으로 내보내지 않는다(None = 답변 무변경).
계획: plans/20261129-0937-hermes-consult-fabrication-guard.md (ai-movie-project)
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict

from . import guard

logger = logging.getLogger(__name__)
_MAX_SESSIONS = 500
_lock = threading.Lock()
_consulted: "OrderedDict[str, set[str]]" = OrderedDict()


def _add(session_id, profiles) -> None:
    if not session_id or not profiles:
        return
    with _lock:
        _consulted.setdefault(session_id, set()).update(profiles)
        _consulted.move_to_end(session_id)
        while len(_consulted) > _MAX_SESSIONS:
            _consulted.popitem(last=False)


def _get(session_id) -> set[str]:
    with _lock:
        return set(_consulted.get(session_id, ()))


def on_pre_llm_call(session_id=None, conversation_history=None, **_):
    try:
        _add(session_id, guard.consulted_from_history(conversation_history))
    except Exception as exc:  # noqa: BLE001
        logger.warning("consult_guard pre_llm_call: %s", exc)
    return None


def on_post_tool_call(tool_name=None, args=None, session_id=None, status=None, **_):
    try:
        _add(session_id, guard.consulted_from_tool(tool_name, args, status))
    except Exception as exc:  # noqa: BLE001
        logger.warning("consult_guard post_tool_call: %s", exc)
    return None


def on_transform_llm_output(response_text=None, session_id=None, **_):
    try:
        out = guard.guard_response(response_text, _get(session_id))
        if out is not None:
            logger.info("consult_guard: 협의 기록 없는 주장 고지 (session=%s)", session_id)
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("consult_guard transform_llm_output: %s", exc)
        return None


def register(ctx) -> None:
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("post_tool_call", on_post_tool_call)
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
