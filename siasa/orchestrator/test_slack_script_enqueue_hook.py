"""pre_llm_call 훅 테스트 — 결정론 enqueue 로직(슬랙 대본 생성요청 → 제작 큐).

process_payload는 순수함수: payload(dict) + add_topic(stub) → stdout 문자열.
등록은 side-effect(add_topic 호출), 답변은 {"context":...}로 유도. 비매칭/2nd턴 → "" no-op.
"""
import json

import pytest

from slack_script_enqueue_hook import process_payload


def _payload(user_message, is_first_turn=True, **extra):
    base = {"is_first_turn": is_first_turn, "user_message": user_message}
    base.update(extra)
    return {"hook_event_name": "pre_llm_call", "extra": base}


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, topic, angle="", type="C"):
        self.calls.append({"topic": topic, "angle": angle, "type": type})
        return {"id": len(self.calls), "topic": topic, "status": "pending"}


_REPLY = '[Replying to: "오늘 무슨 역할 하는지 한 줄로 알려줘"]  [gdash86] '


def _thread(*user_msgs, assistant="네, 정리해 드렸습니다."):
    """슬랙 스레드 history(user/assistant 교대). 마지막 user가 현재 메시지."""
    hist = []
    for m in user_msgs:
        hist.append({"role": "user", "content": _REPLY + m})
        hist.append({"role": "assistant", "content": assistant})
    return hist[:-1]  # 현재 user 메시지에는 아직 답이 없다


def test_second_turn_explicit_request_enqueues():
    # 스레드 2번째 턴이어도 명시적 생성요청이면 등록한다(2026-11-29 회귀: 첫 턴 게이트로 누락)
    rec = _Recorder()
    out = process_payload(_payload("전세사기 대본 써줘", is_first_turn=False), rec)
    assert [c["topic"] for c in rec.calls] == ["전세사기"]
    assert json.loads(out)["context"]


def test_thread_followup_uses_quoted_topic_from_history():
    # 실제 회귀 재현: 앞 턴에서 따옴표로 준 주제 + "지금까지 조사한 내용으로 대본 써주세요"
    rec = _Recorder()
    cur = "그럼 지금까지 조사한 내용 판단으로 대본을 써주세요."
    hist = _thread("“전세사기 특별법” 영상 제목 3개 추천해줘", cur)
    out = process_payload(
        _payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert [c["topic"] for c in rec.calls] == ["전세사기 특별법"]
    assert "전세사기 특별법" in json.loads(out)["context"]


def test_anaphoric_request_without_history_topic_asks_not_enqueue():
    rec = _Recorder()
    cur = "그럼 지금까지 조사한 내용 판단으로 대본을 써주세요."
    hist = _thread("오늘 무슨 역할 하는지 알려줘", cur,
                   assistant="“다른 주제”를 제안합니다.")  # assistant 따옴표는 주제로 쓰지 않는다
    out = process_payload(
        _payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert rec.calls == []
    assert "주제" in json.loads(out)["context"]


@pytest.mark.parametrize("msg", [
    "아 … 그러면 지금 대본은 작성이 안되있는거야?",
    "그럼 해당 정보 토대로 대본 작성이 가능한가요?",
    "이 내용이 대본을 썻다고 보는거야?",
    "어느정도 됐나요?",
    "대본 다 만들어졌어?",
])
def test_status_questions_in_thread_are_noop(msg):
    # 진행상황·가능여부 질문은 생성요청이 아니다 → 등록하면 중복 제작이 돈다
    rec = _Recorder()
    hist = _thread("“전세사기 특별법” 영상 제목 3개 추천해줘", msg)
    out = process_payload(
        _payload(_REPLY + msg, is_first_turn=False, conversation_history=hist), rec)
    assert out == "" and rec.calls == []


def test_polite_can_you_request_enqueues():
    rec = _Recorder()
    process_payload(_payload("전세사기 특별법 대본 써줄 수 있나요?"), rec)
    assert [c["topic"] for c in rec.calls] == ["전세사기 특별법"]


def test_replying_to_prefix_is_stripped_from_topic():
    rec = _Recorder()
    process_payload(_payload(_REPLY + "국민연금 개혁 대본 써줘"), rec)
    assert [c["topic"] for c in rec.calls] == ["국민연금 개혁"]


def test_quoted_topic_in_current_message_wins():
    rec = _Recorder()
    process_payload(_payload("“전세사기 특별법” 이걸로 대본 작성해주세요"), rec)
    assert [c["topic"] for c in rec.calls] == ["전세사기 특별법"]


def test_history_list_content_parts_supported():
    rec = _Recorder()
    cur = "위 내용으로 대본 만들어줘"
    hist = [{"role": "user", "content": [{"type": "text", "text": "\"금리 인하\" 제목 추천해줘"}]},
            {"role": "assistant", "content": "제목 3개입니다."}]
    process_payload(_payload(cur, is_first_turn=False, conversation_history=hist), rec)
    assert [c["topic"] for c in rec.calls] == ["금리 인하"]


def test_duplicate_active_topic_not_reenqueued():
    rec = _Recorder()
    queue = [{"id": 7, "topic": "전세사기 특별법", "status": "pending"}]
    out = process_payload(_payload("전세사기 특별법 대본 써줘"), rec, load_queue=lambda: queue)
    assert rec.calls == []
    ctx = json.loads(out)["context"]
    assert "id=7" in ctx and "이미" in ctx


def test_done_topic_can_be_reenqueued():
    rec = _Recorder()
    queue = [{"id": 3, "topic": "전세사기 특별법", "status": "done"}]
    process_payload(_payload("전세사기 특별법 대본 써줘"), rec, load_queue=lambda: queue)
    assert [c["topic"] for c in rec.calls] == ["전세사기 특별법"]


def test_queue_load_failure_still_enqueues():
    def broken():
        raise OSError("read fail")

    rec = _Recorder()
    process_payload(_payload("전세사기 특별법 대본 써줘"), rec, load_queue=broken)
    assert len(rec.calls) == 1


def test_non_generation_message_is_noop():
    rec = _Recorder()
    out = process_payload(_payload("오늘 환율 어때?"), rec)
    assert out == "" and rec.calls == []


def test_consult_with_대본_is_noop():
    # "대본"이 있어도 상담성(어때/방향/추천)은 등록하지 않고 디렉터 chat에 맡긴다
    rec = _Recorder()
    out = process_payload(_payload("전세사기 대본 방향 어때?"), rec)
    assert out == "" and rec.calls == []


def test_generation_strips_sender_prefix_and_enqueues():
    rec = _Recorder()
    out = process_payload(_payload("[gdash86] 전세사기 대챈 대본 써줘"), rec)
    assert len(rec.calls) == 1
    assert rec.calls[0]["topic"] == "전세사기 대챈"
    assert rec.calls[0]["type"] == "C"
    parsed = json.loads(out)
    assert "context" in parsed and "1" in parsed["context"]  # id 노출


def test_generation_topic_after_verb():
    rec = _Recorder()
    out = process_payload(_payload("대본 써줘 전세사기 관련"), rec)
    assert len(rec.calls) == 1
    assert rec.calls[0]["topic"] == "전세사기 관련"
    assert json.loads(out)["context"]


def test_empty_topic_asks_user_not_enqueue():
    rec = _Recorder()
    out = process_payload(_payload("대본 써줘"), rec)
    assert rec.calls == []  # 주제 없음 → 등록 안 함
    parsed = json.loads(out)
    assert "context" in parsed and ("주제" in parsed["context"])


def test_malformed_payload_is_noop():
    rec = _Recorder()
    assert process_payload({}, rec) == "" and rec.calls == []
    assert process_payload({"extra": {}}, rec) == "" and rec.calls == []


def test_missing_user_message_is_noop():
    rec = _Recorder()
    out = process_payload(_payload(None), rec)
    assert out == "" and rec.calls == []


def test_enqueue_failure_is_noop_not_crash():
    # add_topic가 던져도 훅은 디렉터를 막지 않는다(빈 출력)
    def boom(topic, angle="", type="C"):
        raise RuntimeError("queue down")

    out = process_payload(_payload("전세사기 대책 대본 작성해줘"), boom)
    assert out == ""


def test_제작_verb_also_triggers():
    rec = _Recorder()
    out = process_payload(_payload("국민연금 개혁 대본 제작해줘"), rec)
    assert len(rec.calls) == 1 and rec.calls[0]["topic"] == "국민연금 개혁"
    assert json.loads(out)["context"]


# --- 리뷰 REQUEST_CHANGES(45cb43d) 재현 케이스 ---

@pytest.mark.parametrize("msg", [
    "대본 진행상황 알려주세요 부탁",
    "대본이 아직 안 나왔는데 확인 부탁드려요",
    "대본 파일 어디 있는지 알려줘 부탁",
    "이 대본 검토 부탁드립니다",
    "대본 1번 어떻게 됐는지 확인 부탁",
    "대본 완성되면 알려 주세요 부탁드립니다",
    "대본 수정해줘 부탁",
    "대본 쓰지 마세요 부탁해요",
    "대본 쓰지 말고 기다려줘",
    "대본 만들지 마",
])
def test_non_generation_부탁_or_negation_is_noop(msg):
    # 생성동사 없이 '부탁'만 있거나 부정형이면 등록하지 않는다(실제 제작이 돈다)
    rec = _Recorder()
    out = process_payload(_payload(msg, is_first_turn=False), rec)
    assert rec.calls == [] and out == ""


@pytest.mark.parametrize("msg,topic", [
    ("대본 작성 부탁드려요 주제는 부동산 PF", "부동산 PF"),
    ("부동산 PF 대본 작성해 주세요", "부동산 PF"),
    ("부동산 PF 대본 써 줘", "부동산 PF"),
    ("대본 써줘 \"A\" 그리고 \"부동산 PF\"", "부동산 PF"),
])
def test_topic_extraction_normalizes_endings_and_quotes(msg, topic):
    rec = _Recorder()
    process_payload(_payload(msg), rec)
    assert [c["topic"] for c in rec.calls] == [topic]


@pytest.mark.parametrize("msg", ["대본 작성해 주세요", "대본 좀 써 주세요"])
def test_request_without_topic_after_normalization_asks(msg):
    rec = _Recorder()
    out = process_payload(_payload(msg), rec)
    assert rec.calls == [] and "주제" in json.loads(out)["context"]


def test_다시_아까_is_anaphoric_and_uses_history():
    rec = _Recorder()
    cur = "아까 쓴 대본 다시 써줘"
    hist = _thread("“전세사기 특별법” 제목 추천해줘", cur)
    process_payload(_payload(_REPLY + cur, is_first_turn=False, conversation_history=hist), rec)
    assert [c["topic"] for c in rec.calls] == ["전세사기 특별법"]


def test_다시_without_history_topic_asks():
    rec = _Recorder()
    out = process_payload(_payload("아까 쓴 대본 다시 써줘", is_first_turn=False), rec)
    assert rec.calls == [] and "주제" in json.loads(out)["context"]


def test_trailing_으로_particle_is_stripped():
    rec = _Recorder()
    process_payload(_payload("전세사기 특별법으로 대본 작성 부탁드립니다"), rec)
    assert [c["topic"] for c in rec.calls] == ["전세사기 특별법"]


def test_말씀드린_주제_is_anaphoric():
    rec = _Recorder()
    out = process_payload(_payload("대본 써줘 말씀드린 주제로", is_first_turn=False), rec)
    assert rec.calls == [] and "주제" in json.loads(out)["context"]
