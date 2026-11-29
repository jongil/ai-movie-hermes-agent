"""pre_llm_call 훅 테스트 — 결정론 enqueue 로직(슬랙 대본 생성요청 → 제작 큐).

process_payload는 순수함수: payload(dict) + add_topic(stub) → stdout 문자열.
등록은 side-effect(add_topic 호출), 답변은 {"context":...}로 유도. 비매칭 → "" no-op.

주제는 따옴표로 명시된 것만 인정한다(현재 메시지, 또는 지시어 요청이면 앞 user 메시지).
따옴표 주제가 없으면 등록하지 않고 되묻는다 — 자유 문장 추출은 엉뚱한 주제를 실제 제작에
넣었다(리뷰 2회: "대본 하나 써줘"→"하나", "오늘 대본 작성해줘"→"오늘").
"""
import json
import time

import pytest

from slack_script_enqueue_hook import process_payload

_REPLY = '[Replying to: "오늘 무슨 역할 하는지 한 줄로 알려줘"]  [gdash86] '


def _payload(user_message, is_first_turn=True, **extra):
    base = {"is_first_turn": is_first_turn, "user_message": user_message}
    base.update(extra)
    return {"hook_event_name": "pre_llm_call", "extra": base}


def _thread(*user_msgs, assistant="네, 정리해 드렸습니다."):
    """슬랙 스레드 history(user/assistant 교대). 마지막 user가 현재 메시지."""
    hist = []
    for m in user_msgs:
        hist.append({"role": "user", "content": _REPLY + m})
        hist.append({"role": "assistant", "content": assistant})
    return hist[:-1]  # 현재 user 메시지에는 아직 답이 없다


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, topic, angle="", type="C"):
        self.calls.append({"topic": topic, "angle": angle, "type": type})
        return {"id": len(self.calls), "topic": topic, "status": "pending"}


def _topics(rec):
    return [c["topic"] for c in rec.calls]


def _is_ask(out):
    return bool(out) and "따옴표" in json.loads(out)["context"]


# --- 등록되는 경우 ---

@pytest.mark.parametrize("msg,topic", [
    ("“전세사기 특별법” 대본 써줘", "전세사기 특별법"),
    ("[gdash86] \"국민연금 개혁\" 대본 제작해줘", "국민연금 개혁"),
    (_REPLY + "“국민연금 개혁” 대본 써줘", "국민연금 개혁"),
    ("“전세사기 특별법” 이걸로 대본 작성해주세요", "전세사기 특별법"),
    ("「금리 인하」 대본 작성 부탁드립니다", "금리 인하"),
    ("‘부동산 PF’ 대본 써 줘", "부동산 PF"),
    ("“전세사기 특별법” 대본 써줄 수 있나요?", "전세사기 특별법"),
    ("\"A\" 그리고 \"부동산 PF\" 대본 써줘", "부동산 PF"),  # 짝 맞는 첫 유효 따옴표
    ("“전세사기 특별법” 대본 써줘요", "전세사기 특별법"),
    ("“전세사기 특별법” 대본 써줄래?", "전세사기 특별법"),
])
def test_quoted_topic_request_enqueues(msg, topic):
    rec = _Recorder()
    out = process_payload(_payload(msg), rec)
    assert _topics(rec) == [topic]
    ctx = json.loads(out)["context"]
    assert topic in ctx and "id=1" in ctx


def test_second_turn_quoted_request_enqueues():
    # 스레드 2번째 턴이어도 등록한다(2026-11-29 회귀: 첫 턴 게이트로 누락)
    rec = _Recorder()
    process_payload(_payload("“전세사기” 대본 써줘", is_first_turn=False), rec)
    assert _topics(rec) == ["전세사기"]


def test_thread_followup_uses_quoted_topic_from_history():
    # 실제 회귀 재현: 앞 턴의 따옴표 주제 + "지금까지 조사한 내용으로 대본 써주세요"
    rec = _Recorder()
    cur = "그럼 지금까지 조사한 내용 판단으로 대본을 써주세요."
    hist = _thread("“전세사기 특별법” 영상 제목 3개 추천해줘", cur)
    out = process_payload(
        _payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert _topics(rec) == ["전세사기 특별법"]
    assert "전세사기 특별법" in json.loads(out)["context"]


def test_다시_아까_is_anaphoric_and_uses_history():
    rec = _Recorder()
    cur = "아까 쓴 대본 다시 써줘"
    hist = _thread("“전세사기 특별법” 제목 추천해줘", cur)
    process_payload(_payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert _topics(rec) == ["전세사기 특별법"]


def test_history_list_content_parts_supported():
    rec = _Recorder()
    cur = "위 내용으로 대본 만들어줘"
    hist = [{"role": "user", "content": [{"type": "text", "text": "\"금리 인하\" 제목 추천해줘"}]},
            {"role": "assistant", "content": "제목 3개입니다."}]
    process_payload(_payload(cur, is_first_turn=False, conversation_history=hist), rec)
    assert _topics(rec) == ["금리 인하"]


def test_history_uses_most_recent_user_quote():
    rec = _Recorder()
    cur = "그 주제로 대본 써줘"
    hist = _thread("“환율 급등” 어때?", "“전세사기 특별법”은?", cur)
    process_payload(_payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert _topics(rec) == ["전세사기 특별법"]


# --- 등록하지 않고 되묻는 경우 (요청은 맞지만 주제가 명시되지 않음) ---

@pytest.mark.parametrize("msg", [
    "대본 써줘",
    "대본 작성해 주세요",
    "대본 좀 써 주세요",
    "전세사기 대챈 대본 써줘",            # 따옴표 없는 주제는 되묻는다
    "전세사기 특별법으로 대본 작성 부탁드립니다",
    # 2차 리뷰가 찾은 엉뚱한 주제 등록 사례
    "대본 하나 써줘",
    "새 대본 하나 써줘",
    "대본 한 편 만들어 주세요",
    "오늘 대본 작성해줘",
    "대본 써줘 ㅋㅋ",
    "\"A\" 그리고 \"B\" 대본 써줘",          # 2자 미만 따옴표만 있음
    "“A 아니고 “B” 대본 써줘",                # 따옴표가 섞인 후보는 주제가 아니다
    "“대본 써줘” 대본 써줘",                  # 요청 문구 자체를 주제로 쓰지 않는다
    "대본 썼어? 다시 써줘",
    "대본 쓰고 있어? 써줘",
])
def test_request_without_quoted_topic_asks_not_enqueue(msg):
    rec = _Recorder()
    out = process_payload(_payload(msg, is_first_turn=False), rec)
    assert rec.calls == [] and _is_ask(out)


def test_anaphoric_request_without_history_topic_asks():
    rec = _Recorder()
    cur = "그럼 지금까지 조사한 내용 판단으로 대본을 써주세요."
    hist = _thread("오늘 무슨 역할 하는지 알려줘", cur,
                   assistant="“다른 주제”를 제안합니다.")  # assistant 따옴표는 주제로 쓰지 않는다
    out = process_payload(
        _payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert rec.calls == [] and _is_ask(out)


def test_non_anaphoric_request_ignores_history_quote():
    # 지시어가 없으면 앞 대화 따옴표를 끌어오지 않는다(오래된 주제 오등록 방지)
    rec = _Recorder()
    cur = "대본 하나 써줘"
    hist = _thread("“전세사기 특별법” 제목 추천해줘", cur)
    out = process_payload(_payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert rec.calls == [] and _is_ask(out)


# --- 아무것도 하지 않는 경우 (생성요청이 아님) ---

@pytest.mark.parametrize("msg", [
    "오늘 환율 어때?",
    "“전세사기” 대본 방향 어때?",
    "아 … 그러면 지금 대본은 작성이 안되있는거야?",
    "그럼 해당 정보 토대로 대본 작성이 가능한가요?",
    "이 내용이 대본을 썻다고 보는거야?",
    "어느정도 됐나요?",
    "대본 다 만들어졌어?",
    "대본 진행상황 알려주세요 부탁",
    "대본이 아직 안 나왔는데 확인 부탁드려요",
    "대본 파일 어디 있는지 알려줘 부탁",
    "이 대본 검토 부탁드립니다",
    "대본 1번 어떻게 됐는지 확인 부탁",
    "대본 완성되면 알려 주세요 부탁드립니다",
    "대본 수정해줘 부탁",
    "“전세사기” 대본 쓰지 마세요 부탁해요",
    "대본 쓰지 말고 기다려줘",
    "대본 만들지 마",
    "[시스템] 사용자의 대본 생성요청을 제작 큐에 등록함(id=4, 주제: 전세사기)",
    # 3차 리뷰: 요청 어미 뒤에 다른 말이 붙으면(전언·과거·취소·대체) 요청이 아니다
    "“전세사기” 대본 써 달라고 했는데 왜 안돼?",
    "“전세사기” 대본 써달라고 한 거 어떻게 됐어요?",
    "\"대본 써줘\"라고 말하면 돼?",
    "(예: “전세사기 특별법” 대본 써줘) 이렇게 안내받았어요",
    "“전세사기” 대본 써줘라고 하면 되나요",
    "아까 “X주제” 대본 써줘라고 했는데 취소할게요",
    "“전세사기” 대본 써줘 취소해줘",
    "“전세사기” 대본 써줘 말고 요약해줘",
    "“전세사기” 대본 써줘. 아 취소",
    "대본 써줘 전세사기 관련",
    "금리 인하 대본 써줘 급하게",
    "대본 써줘 \"A\" 그리고 \"부동산 PF\"",
    "대본 만들어줘 토픽: 부동산",
])
def test_non_generation_is_noop(msg):
    rec = _Recorder()
    hist = _thread("“전세사기 특별법” 영상 제목 3개 추천해줘", msg)
    out = process_payload(
        _payload(_REPLY + msg, is_first_turn=False, conversation_history=hist), rec)
    assert out == "" and rec.calls == []


@pytest.mark.parametrize("msg", [
    "“전세사기” 대본 안 써줘도 돼",
    "“전세사기” 대본 써줘야 하는데 아직이야",
    "“전세사기” 대본 써주지 마",
])
def test_negation_and_obligation_with_quote_is_noop(msg):
    rec = _Recorder()
    out = process_payload(_payload(msg), rec)
    assert out == "" and rec.calls == []


# --- 큐 중복·실패 처리 ---

def test_duplicate_active_topic_not_reenqueued():
    rec = _Recorder()
    queue = [{"id": 7, "topic": "전세사기 특별법", "status": "pending"}]
    out = process_payload(_payload("“전세사기 특별법” 대본 써줘"), rec, load_queue=lambda: queue)
    assert rec.calls == []
    ctx = json.loads(out)["context"]
    assert "id=7" in ctx and "이미" in ctx


def test_done_topic_can_be_reenqueued():
    rec = _Recorder()
    queue = [{"id": 3, "topic": "전세사기 특별법", "status": "done"}]
    process_payload(_payload("“전세사기 특별법” 대본 써줘"), rec, load_queue=lambda: queue)
    assert _topics(rec) == ["전세사기 특별법"]


def test_queue_load_failure_still_enqueues():
    def broken():
        raise OSError("read fail")

    rec = _Recorder()
    process_payload(_payload("“전세사기 특별법” 대본 써줘"), rec, load_queue=broken)
    assert len(rec.calls) == 1


def test_enqueue_failure_is_noop_not_crash():
    def boom(topic, angle="", type="C"):
        raise RuntimeError("queue down")

    assert process_payload(_payload("“전세사기 대책” 대본 작성해줘"), boom) == ""


# --- 입력 이상 ---

def test_malformed_payload_is_noop():
    rec = _Recorder()
    assert process_payload({}, rec) == "" and rec.calls == []
    assert process_payload({"extra": {}}, rec) == "" and rec.calls == []


def test_missing_user_message_is_noop():
    rec = _Recorder()
    assert process_payload(_payload(None), rec) == "" and rec.calls == []


# --- 3차 리뷰 보강 ---

def test_history_skips_correction_and_review_messages():
    # 지시어 요청은 정정·검토 메시지의 따옴표를 주제로 쓰지 않는다
    rec = _Recorder()
    cur = "그 주제로 대본 써줘"
    hist = _thread("“A주제” 대본 써줘", "다른 얘기 “C주제” 검토해줘",
                   "“B주제” 틀렸어요 “D주제”는 아닙니다", cur)
    process_payload(_payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert _topics(rec) == ["A주제"]


def test_long_unclosed_quote_input_is_fast_noop():
    # 닫히지 않은 따옴표가 많은 긴 붙여넣기에서 훅이 멈추면 안 된다
    rec = _Recorder()
    msg = "“a" * 50000 + " 대본 써줘"
    start = time.perf_counter()
    out = process_payload(_payload(msg), rec)
    assert time.perf_counter() - start < 1.0
    assert out == "" and rec.calls == []


def test_long_history_message_is_fast():
    rec = _Recorder()
    cur = "지금까지 내용으로 대본 써줘"
    hist = [{"role": "user", "content": "“a" * 50000},
            {"role": "assistant", "content": "네"},
            {"role": "user", "content": cur}]
    start = time.perf_counter()
    process_payload(_payload(cur, is_first_turn=False, conversation_history=hist), rec)
    assert time.perf_counter() - start < 1.0
    assert rec.calls == []


@pytest.mark.parametrize("bad", [123, ["“전세사기” 대본 써줘"], {"a": 1}])
def test_non_string_user_message_is_noop(bad):
    rec = _Recorder()
    assert process_payload(_payload(bad), rec) == "" and rec.calls == []


# --- 재측정(2026-11-29) 후속: 등록 직후 "제작이 시작됐다"는 거짓 보고 ---

def test_enqueued_context_says_not_started_yet():
    # 등록 직후 행은 pending(아직 시작 전)이다. 예전 문구 "백그라운드로 제작한다"를 디렉터가
    # "제작 프로세스가 진행 중입니다", "공정에 들어갔습니다"로 옮겼다(재측정 I 시나리오 T3~T4).
    out = process_payload(_payload("“금리 인하” 대본 써줘"), _Recorder())
    ctx = json.loads(out)["context"]
    assert "pending" in ctx and "아직 시작 전" in ctx and "15분" in ctx
    assert "공정에 들어갔다" in ctx  # 금지 표현을 명시
    assert "백그라운드로" not in ctx
