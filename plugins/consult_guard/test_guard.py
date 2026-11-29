"""consult_guard 테스트 — 협의 기록 없는 "협의 결과" 주장에 고지 한 줄을 덧붙인다."""
import json
from pathlib import Path

import pytest

import consult_guard as plugin
from consult_guard import guard as g

_CASES = json.loads((Path(__file__).parent / "eval_cases.json").read_text(encoding="utf-8"))["cases"]


# --- 실제 측정 답변(샌드박스 2회, 2026-11-29) ---

@pytest.mark.parametrize("case", _CASES, ids=[c["id"] for c in _CASES])
def test_eval_replies(case):
    assert g.unbacked(case["reply"], case["consulted"]) == case["expect"]


def test_eval_fixture_has_both_kinds():
    assert sum(bool(c["expect"]) for c in _CASES) >= 9
    assert sum(not c["expect"] for c in _CASES) >= 30


# --- 협의 호출 인식 ---

@pytest.mark.parametrize("name,args,status,want", [
    ("terminal", {"command": '/opt/hermes/.venv/bin/hermes -p writer chat -q "구성 알려줘"'}, "ok", {"writer"}),
    ("terminal", '{"command": "hermes -p seo-director chat -q \\"제목\\""}', "ok", {"seo-director"}),
    ("terminal", {"command": "hermes -p trend-researcher chat -q x && hermes -p writer chat -q y"}, None,
     {"trend-researcher", "writer"}),
    ("terminal", {"command": "hermes -p writer chat -q x"}, "error", set()),  # 실패한 호출은 협의 아님
    ("term", {"command": "hermes -p writer chat -q x"}, "ok", set()),  # 깨진 도구 이름은 실행 안 됨
    ("trend-researcher", {"query": "금리 인하"}, "ok", set()),
    ("terminal", {"command": "python3 /opt/data/db/topics/topic_queue.py list"}, "ok", set()),
    ("terminal", {"command": "hermes -p default chat -q x"}, "ok", set()),
    ("terminal", None, "ok", set()),
    ("terminal", "not json", "ok", set()),
])
def test_consulted_from_tool(name, args, status, want):
    assert g.consulted_from_tool(name, args, status) == want


def test_consulted_from_history_reads_previous_turns():
    hist = [
        {"role": "user", "content": "제목 추천해줘"},
        {"role": "assistant", "tool_calls": [{"function": {
            "name": "terminal", "arguments": json.dumps({"command": "hermes -p seo-director chat -q t"})}}]},
        {"role": "tool", "content": "{...}"},
        {"role": "assistant", "tool_calls": [{"function": {"name": "term", "arguments": "{}"}}]},
        "broken", {"role": "assistant", "tool_calls": None},
    ]
    assert g.consulted_from_history(hist) == {"seo-director"}
    assert g.consulted_from_history(None) == set()


# --- 주장 판정 ---

@pytest.mark.parametrize("text,want", [
    ("trend-researcher 협의 결과, 실전 대응 앵글이 좋습니다.", {"trend-researcher"}),
    ("**Trend Researcher:** 금리 인하는 자산에 직결됩니다.", {"trend-researcher"}),
    ("1. **작가(writer)**: 양날의 검으로 구성하세요.", {"writer"}),
    ("[seo-director 제안] 1. 내 보증금은?", {"seo-director"}),
    ("**[seo-director's input]**\nThe specialist suggested urgency.", {"seo-director"}),
    ("writer의 의견을 바탕으로 정리했습니다.", set()),  # 약한 날조는 놓친다(강한 신호만, 2026-11-29)
    # 주장이 아닌 것
    ("필요하시면 writer와 협의하여 보완 방향을 잡겠습니다.", set()),  # 예정
    ("먼저 구성(writer)과 트렌드(trend-researcher) 측면에서 검토하겠습니다.", set()),
    ("원인: `writer` 단계에서 결과값을 받아오지 못하는 오류(HTTP 503)가 발생했습니다.", set()),
    ("writer는 대본 본문을 담당하는 프로필입니다.", set()),  # 역할 설명(보고 표현 없음)
    ("copywriter 관점에서 보면 제목이 깁니다.", set()),
    ("전문 프로필과 협의한 결과를 검수·통합하는 오케스트레이터입니다.", set()),  # 이름 없음
    ("", set()),
])
def test_claimed_profiles(text, want):
    assert g.claimed_profiles(text) == want


def test_non_string_text_is_ignored():
    assert g.claimed_profiles(None) == set()
    assert g.guard_response(None, set()) is None


def test_guard_appends_notice_and_keeps_original():
    text = "**Trend Researcher:** 금리 인하는 자산에 직결됩니다."
    out = g.guard_response(text, set())
    assert out == text + "\n\n※ 이번 대화에서 trend-researcher 호출 기록은 없습니다."
    assert g.guard_response(text, {"trend-researcher"}) is None


def test_long_text_is_bounded():
    text = "writer 의견: 좋습니다. " * 50000
    assert g.claimed_profiles(text) == {"writer"}


# --- 플러그인 훅 (세션별 기록) ---

@pytest.fixture(autouse=True)
def _clean_state():
    plugin._consulted.clear()
    yield
    plugin._consulted.clear()


def test_hooks_flag_unbacked_claim():
    plugin.on_pre_llm_call(session_id="s1", conversation_history=[])
    out = plugin.on_transform_llm_output(response_text="writer 의견: 구성 좋음.", session_id="s1")
    assert out and out.endswith("※ 이번 대화에서 writer 호출 기록은 없습니다.")


def test_hooks_accept_this_turn_tool_call():
    plugin.on_pre_llm_call(session_id="s1", conversation_history=[])
    plugin.on_post_tool_call(tool_name="terminal", args={"command": "hermes -p writer chat -q x"},
                             session_id="s1", status="ok")
    assert plugin.on_transform_llm_output(response_text="writer 의견: 구성 좋음.", session_id="s1") is None


def test_hooks_accept_consult_from_history():
    hist = [{"role": "assistant", "tool_calls": [{"function": {
        "name": "terminal", "arguments": {"command": "hermes -p writer chat -q x"}}}]}]
    plugin.on_pre_llm_call(session_id="s1", conversation_history=hist)
    assert plugin.on_transform_llm_output(response_text="앞서 writer가 제안한 구성대로 갑니다.",
                                          session_id="s1") is None


def test_sessions_are_isolated():
    plugin.on_post_tool_call(tool_name="terminal", args={"command": "hermes -p writer chat -q x"},
                             session_id="s1", status="ok")
    assert plugin.on_transform_llm_output(response_text="writer 의견: 좋음.", session_id="s2")


def test_session_store_is_bounded():
    for i in range(plugin._MAX_SESSIONS + 50):
        plugin.on_post_tool_call(tool_name="terminal", args={"command": "hermes -p writer chat -q x"},
                                 session_id=f"s{i}", status="ok")
    assert len(plugin._consulted) == plugin._MAX_SESSIONS
    assert "s0" not in plugin._consulted


def test_hooks_never_raise(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(g, "guard_response", boom)
    monkeypatch.setattr(g, "consulted_from_history", boom)
    monkeypatch.setattr(g, "consulted_from_tool", boom)
    assert plugin.on_transform_llm_output(response_text="writer 의견", session_id="s1") is None
    assert plugin.on_pre_llm_call(session_id="s1", conversation_history=[]) is None
    assert plugin.on_post_tool_call(tool_name="terminal", args={}, session_id="s1") is None


def test_register_wires_three_hooks():
    seen = []

    class Ctx:
        def register_hook(self, name, cb):
            seen.append(name)

    plugin.register(Ctx())
    assert seen == ["pre_llm_call", "post_tool_call", "transform_llm_output"]


# --- 리뷰(4beb280) 반영: 협의 명령 형태 / 보고 어휘 ---

@pytest.mark.parametrize("cmd,want", [
    ("hermes --yolo -p writer chat -q x", {"writer"}),
    ("hermes -p=writer chat -q x", {"writer"}),
    ("hermes --profile seo-director chat -q x", {"seo-director"}),
    ("/opt/hermes/.venv/bin/hermes -p writer -z '구성 알려줘'", {"writer"}),
    ("hermes -p trend-researcher --oneshot q", {"trend-researcher"}),
    ('hermes -p "writer" chat -Q -q x', {"writer"}),
    ("cd /opt/data && hermes -p writer chat -q x", {"writer"}),
    ("HERMES_X=1 hermes -p writer chat -q x", {"writer"}),
    # 협의가 아닌 것
    ("hermes -p writers chat -q x", set()),
    ("hermes -p writer status", set()),
])
def test_consult_command_forms(cmd, want):
    assert g.consulted_from_tool("terminal", {"command": cmd}, "ok") == want


@pytest.mark.parametrize("text,want", [
    ("seo-director한테 물어봤더니 제목에 숫자를 넣으래요.", {"seo-director"}),
    ("**Writer** says the intro is fine.", {"writer"}),
    ("리서처가 알려준 바로는 검색량이 늘었습니다.", {"trend-researcher"}),
    ("writer가 도입부를 짧게 하라고 말했습니다.", {"writer"}),
    ("According to trend-researcher, interest is rising.", {"trend-researcher"}),
    ("필요하면 writer에게 물어보겠습니다.", set()),  # 예정은 여전히 제외
])
def test_more_report_vocabulary(text, want):
    assert g.claimed_profiles(text) == want


# --- 2차 리뷰(23dd387) 반영: 정직한 문장 오탐 / 래퍼·따옴표 명령 ---

@pytest.mark.parametrize("text", [
    "trend-researcher는 트렌드 분석을 담당합니다.",
    "사용자께서 작가 의견을 원하신다고 하셨는데, 먼저 방향을 정해 주세요.",
    "작가 대본 요약을 원하시나요?",
    "작가에게 요청하면 초안 결과를 받을 수 있습니다.",
    "원하시면 writer 의견도 구해볼 수 있습니다.",
    "seo-director가 필요하면 제목 추천을 받아볼 수 있습니다.",
    "작가의 결과물은 아직 없습니다.",
    "제가 직접 분석한 내용입니다. writer 협의는 하지 않았어요.",
    "writer 협의 없이 제가 작성한 초안입니다.",
    "writer와 협의하여 보완 방향을 잡겠습니다.",
    "writer 의견을 받아 보겠습니다.",
    "대본은 writer 프로필이 작성합니다.",
])
def test_honest_sentences_not_flagged(text):
    assert g.claimed_profiles(text) == set()


@pytest.mark.parametrize("text,want", [
    ("작가 생각: 훌륭한 주제입니다.", {"writer"}),
    ("writer의 판단으로는 도입부가 깁니다.", set()),  # 약한 날조는 놓친다
    ("작가와 논의한 바로는 구성이 괜찮습니다.", {"writer"}),
    ("트렌드 리서처가 어제 알려준 내용 기준으로 진행할게요.", {"trend-researcher"}),
    ("trend-researcher 협의 결과를 바탕으로 정리하겠습니다.", {"trend-researcher"}),
])
def test_more_fabrications_flagged(text, want):
    assert g.claimed_profiles(text) == want


@pytest.mark.parametrize("cmd,want", [
    ("timeout 300 hermes -p writer chat -q hi", {"writer"}),
    ("sudo hermes -p writer chat -q hi", {"writer"}),
    ("env X=1 hermes -p writer chat -q hi", {"writer"}),
    ("nohup hermes -p writer chat -q hi &", {"writer"}),
    ('bash -c "hermes -p writer chat -q hi"', {"writer"}),
    ("bash -lc 'timeout 60 hermes -p seo-director chat -q hi'", {"seo-director"}),
    ("echo $(hermes -p writer chat -q hi)", {"writer"}),
    ("(hermes -p writer chat -q hi)", {"writer"}),
    ("docker exec -u 1000 hermes /opt/hermes/.venv/bin/hermes -p writer chat -q hi", {"writer"}),
    ('hermes chat -q "a; b" -p writer', {"writer"}),
    ('hermes chat -q "a\nb" -p writer', {"writer"}),
    ('hermes chat -Q -q "요약 & 정리" --profile trend-researcher', {"trend-researcher"}),
    ('hermes chat -q "주제 -p seo-director 어때" -p writer', {"writer"}),
    ("hermes -p seo-director -p writer chat -q x", {"writer"}),  # argparse처럼 마지막 값
    ('hermes -p writer chat -q "--help 같은 단어가 있어도"', {"writer"}),
])
def test_command_wrappers_and_quoting(cmd, want):
    assert g.consulted_from_tool("terminal", {"command": cmd}, "ok") == want


# --- 3차 리뷰(adaa741) 반영: 큐 등록·대기 문구 오탐 / 놓치던 날조 ---

@pytest.mark.parametrize("text", [
    "큐에 등록했습니다. writer가 작성하면 결과를 알려드립니다.",
    "writer에 요청을 보냈고 결과를 기다리는 중입니다.",
    "writer가 대본을 완성하면 결과 파일 위치를 안내드릴게요.",
    "트렌드 리서처가 필요하다고 판단했습니다.",
    "다음은 seo-director 제안 받을게요.",
    "작가 협의는 생략했고 제 의견입니다.",
    "작가 의견을 구하려면 말씀해 주세요.",
])
def test_queue_and_wait_sentences_not_flagged(text):
    assert g.claimed_profiles(text) == set()


@pytest.mark.parametrize("text,want", [
    ("작가에게 물어보니 도입부를 줄이자고 합니다.", {"writer"}),
    ("작가와 상의했는데 구성은 이대로 가도 됩니다.", {"writer"}),
    ("작가 측에서 이런 답변이 왔습니다.", {"writer"}),
    ("트렌드 리서처 보고: 검색량이 늘었습니다.", {"trend-researcher"}),
    ("seo-director가 제목을 골라줬어요.", {"seo-director"}),
    ("트렌드 리서처는 이 주제가 핫하다고 했어요.", {"trend-researcher"}),
    ("Writer responded with a draft.", {"writer"}),
    ("trend-researcher 분석 결과, 30대 관심이 높습니다.", set()),  # "분석 결과"는 파일명에도 붙어 강한 신호에서 뺐다(5차 리뷰)
])
def test_third_review_fabrications_flagged(text, want):
    assert g.claimed_profiles(text) == want


def test_attached_profile_option():
    assert g.consulted_from_tool("terminal", {"command": "hermes -pwriter chat -q x"}, "ok") == {"writer"}


# --- 4차 리뷰(d7e3a66) → 사용자 결정: 강한 신호만 ---

@pytest.mark.parametrize("text", [
    "writer 작업 결과 pending 상태",
    "writer 처리 결과 done 입니다",
    "writer의 결과물은 pending입니다",
    "writer 대본 결과가 나왔습니다",
    "writer 결과: 4000자 완성",
    "seo-director 결과가 도착했습니다",
    "writer 처리 결과를 확인했습니다. done",
    "작가가 쓴 결과 4000자입니다",
    "작가 의견을 듣고 싶으시면 말씀해 주세요",
    "writer와 협의하여 보완하겠습니다.",
    "writer와 협의해서 진행하면 됩니다.",
])
def test_queue_status_sentences_not_flagged(text):
    assert g.claimed_profiles(text) == set()


@pytest.mark.parametrize("text,want", [
    ("seo-director와 협의하여 긴박함을 강조하는 방향으로 도출했습니다.", {"seo-director"}),
    ("writer가 A안을 제안했습니다.", {"writer"}),
])
def test_explicit_past_consultation_flagged(text, want):
    assert g.claimed_profiles(text) == want


def test_negation_does_not_eat_jean():
    # "제안했"의 "안했"을 부정("안 했")으로 오인하던 문제
    assert g.claimed_profiles("writer가 A안을 제안했습니다.") == {"writer"}
    assert g.claimed_profiles("writer 협의는 안 했습니다.") == set()


# --- 5차 리뷰(f787233) 반영 + 사용자 결정: 고지는 사실만 ---

@pytest.mark.parametrize("text", [
    "writer: done",
    "작가: 대본 생성 대기 중",
    "writer 분석 결과: 완료",
    "writer와 협의하여 대본을 큐에 등록했습니다.",
    "writer와 협의해서 대본 요청을 큐에 넣었습니다.",
    "writer가 제안했던 주제는 큐에 있습니다.",
    "작가가 알려준 경로에 저장했습니다.",
    "writer가 작성한 분석 결과 파일은 outputs/에 있습니다.",
    "trend-researcher 분석 결과 파일이 생성되었습니다.",
    "Writer said nothing yet.",
    "writer says the draft is queued",
    "리서처와 협의한 결과를 보시려면 요청하세요.",
])
def test_fifth_review_honest_sentences(text):
    assert g.claimed_profiles(text) == set()


def test_notice_is_factual_only():
    assert g.notice(["writer", "seo-director"]) == "\n\n※ 이번 대화에서 writer, seo-director 호출 기록은 없습니다."


@pytest.mark.parametrize("text,want", [
    ("**작가(writer)**:\n도입부를 줄이세요.", {"writer"}),
    ("**Writer:**\n- 도입부를 줄이세요.", {"writer"}),
    ("Writer: 도입부가 길어서 시청자가 이탈할 수 있으니 줄이세요", {"writer"}),
])
def test_label_header_forms_still_flagged(text, want):
    assert g.claimed_profiles(text) == want


# --- 6차 리뷰(7da31b3) 반영: 줄 이어쓰기 협의 / ReDoS / 진행 상태 불릿 ---

@pytest.mark.parametrize("cmd", [
    'hermes -p writer \\\n  chat -q "hi"',
    '/opt/hermes/.venv/bin/hermes \\\n  -p writer \\\n  chat \\\n  -q "긴 질문"',
    'hermes -p writer \\\r\n chat -q hi',
])
def test_line_continuation_is_credited(cmd):
    assert g.consulted_from_tool("terminal", {"command": cmd}, "ok") == {"writer"}


@pytest.mark.parametrize("text", [
    "writer" + " " * 4000 + "x",
    "writer " * 3000,
    "(writer)" * 2500,
    "작가" + "\t" * 4000 + ":",
])
def test_pathological_text_is_fast(text):
    import time
    t0 = time.perf_counter()
    g.claimed_profiles(text)
    assert time.perf_counter() - t0 < 0.5


@pytest.mark.parametrize("text", [
    "현재 큐 상태입니다.\n- writer: 대본 작성 중 (3/5 섹션)\n- seo-director: 대기",
    "- writer: 섹션 2 진행 중입니다",
    "- trend-researcher: 처리 중, 잠시만 기다려 주세요",
    "trend-researcher의 알려준 결과가 없어서 제가 정리했습니다.",
])
def test_progress_bullets_not_flagged(text):
    assert g.claimed_profiles(text) == set()


# --- 7차 리뷰(ee5be2a) → 사용자 결정: 구조 변경 ---
# 협의 인정은 넉넉하게: 엄격한 셸 파싱(strict) ∪ 느슨한 존재 확인(loose).
# 협의를 놓치면 사실 고지가 거짓이 되지만, 과하게 인정하면 고지를 하나 덜 붙일 뿐이다.
from consult_guard import commands as cmds


@pytest.mark.parametrize("cmd", [
    "echo hermes -p writer chat",
    "hermes -p writer chat --help",
    "hermes -p writer chat-x",
    "grep 'hermes -p writer chat' log.txt",
    "hermes -p writer gateway status # chat",
    "hermes -p writer setup -z x",
    'hermes -p writer chat -q "unterminated',
])
def test_strict_parser_rejects_but_loose_credits(cmd):
    assert cmds.strict_profiles_in_command(cmd) == set()
    assert g.consulted_from_tool("terminal", {"command": cmd}, "ok") == {"writer"}


@pytest.mark.parametrize("cmd,want", [
    ("timeout 600 bash -c 'hermes -p writer chat -q x'", {"writer"}),
    ("nohup bash -c 'hermes -p writer chat -q x' &", {"writer"}),
    ("sudo -u u bash -lc 'hermes -p writer chat -q x'", {"writer"}),
    ("env A=1 sh -c 'hermes --profile seo-director -z hi'", {"seo-director"}),
    ('docker exec -u 1000 hermes sh -c "hermes -p writer chat -q x"', {"writer"}),
    ("echo 'hermes -p writer chat -q x' | bash", {"writer"}),
    ("cat > p <<'EOF'\nIt's a test\nEOF\nhermes -p writer chat -q \"$(cat p)\"", {"writer"}),
    ("hermes -p writer -r abc chat -q x", {"writer"}),
    ("hermes -p writer -c chat -q x", {"writer"}),
    ("OUT=`hermes -p writer chat -q x`", {"writer"}),
    ("hermes -p writers chat -q x", set()),
    ("hermes -p writer status", set()),
    ("python3 /opt/data/db/topics/topic_queue.py list", set()),
])
def test_seventh_review_consult_forms(cmd, want):
    assert g.consulted_from_tool("terminal", {"command": cmd}, "ok") == want


@pytest.mark.parametrize("ws", ["\r", "\x0b", "\x0c", "\x85", "\u2003", "\u202f", " ", "\t", "\u3000"])
def test_any_whitespace_run_is_fast(ws):
    import time
    for text in ("writer" + ws * 2000 + "x", ("writer" + ws * 1990 + ".\n") * 10, "작가" + ws * 5000 + ":"):
        t0 = time.perf_counter()
        g.claimed_profiles(text)
        assert time.perf_counter() - t0 < 0.3


def test_many_hermes_tokens_is_fast():
    import time
    t0 = time.perf_counter()
    g.consulted_from_tool("terminal", {"command": "hermes " * 20000}, "ok")
    assert time.perf_counter() - t0 < 1.0


def test_offer_receive_form_not_flagged():
    assert g.claimed_profiles("writer 협의 결과를 받으려면 말씀해 주세요.") == set()


def test_markup_between_spaces_is_fast_and_handled():
    import time
    t0 = time.perf_counter()
    g.claimed_profiles("writer" + " * " * 3000 + ":")
    assert time.perf_counter() - t0 < 0.3
    assert g.claimed_profiles("[**seo-director** 제안] 1. 제목") == {"seo-director"}
