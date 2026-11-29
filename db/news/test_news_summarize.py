"""요약 테스트: ASB 호출 페이로드·키 로딩·출력 파싱·숫자 게이트·작가 작업 중 스킵·언로드 (가짜 HTTP)."""
import json

import pytest

import news_summarize as nz

ISSUE = {
    "cluster_id": "c_p",
    "title": "국민연금 적립금 석달만에 202조원 감소",
    "titles": ["국민연금 적립금 석달만에 202조원 감소", "국민연금, 석달 새 적립금 202조 줄어"],
    "outlets": ["경향신문", "연합뉴스"],
    "sources": [
        {"name": "연합뉴스", "url": "https://y/1", "title": "국민연금 적립금 석달만에 202조원 감소",
         "snippet": "국민연금 기금 적립금이 3분기 석 달 사이 202조원 줄었다. 국내 주식 하락 영향이 컸다. " * 4},
        {"name": "경향신문", "url": "https://k/1", "title": "국민연금, 석달 새 적립금 202조 줄어",
         "snippet": "3분기 수익률은 13%로 집계됐다."},
    ],
}
SHORT = {**ISSUE, "sources": [{**ISSUE["sources"][1], "snippet": "짧다"}]}
CFG = nz.Config(asb_url="http://gw:8000", api_key="k-secret", ollama_url="http://ol:11434", model="gemma4:12b")


class FakePost:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self, url, payload, headers, timeout):
        self.calls.append({"url": url, "payload": payload, "headers": headers})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply(url, payload) if callable(self.reply) else self.reply


GOOD = {"prompt": "요약: 국민연금 적립금이 3분기에 202조원 줄었다.\n요약: 국내 주식 하락 영향이 컸다.\n"
                  "시청자 연결: 노후 자금을 맡긴 가입자라면 운용 성과를 지켜볼 필요가 있다."}

SHORT_GOOD = {"prompt": "요약: 국민연금 적립금이 크게 줄었다.\n시청자 연결: 가입자라면 지켜볼 필요가 있다."}


def test_load_asb_env_reads_only_asb_lines(tmp_path):
    p = tmp_path / ".env"
    p.write_text('SLACK_BOT_TOKEN=xoxb-nope\nASB_GATEWAY_URL="http://gateway:8000"\n# c\nASB_API_KEY=abc\n',
                 encoding="utf-8")
    assert nz.load_asb_env(p) == {"ASB_GATEWAY_URL": "http://gateway:8000", "ASB_API_KEY": "abc"}


def test_build_prompt_uses_one_line_for_short_sources_and_budgets_length():
    _, user, lines = nz.build_prompt(ISSUE)
    assert lines == 3 and len(user) <= nz.PROMPT_CHAR_BUDGET
    _, _, short_lines = nz.build_prompt(SHORT)
    assert short_lines == 1


def test_summarize_issue_posts_to_asb_with_auth_and_returns_parsed_lines():
    post = FakePost(GOOD)
    out = nz.summarize_issue(ISSUE, post, CFG)
    assert out["lines"] == ["국민연금 적립금이 3분기에 202조원 줄었다.", "국내 주식 하락 영향이 컸다."]
    assert out["why"].startswith("노후 자금")
    call = post.calls[0]
    assert call["url"] == "http://gw:8000/v1/prompts"
    assert call["headers"]["Authorization"] == "Bearer k-secret"
    assert call["payload"]["model"] == "gemma4:12b"


def test_summarize_issue_rejects_unsupported_numbers():
    bad = {"prompt": "요약: 적립금이 300조원 줄었다.\n시청자 연결: 중요하다."}
    with pytest.raises(nz.SummaryRejected, match="300조"):
        nz.summarize_issue(ISSUE, FakePost(bad), CFG)


def test_summarize_issue_rejects_unparseable_output():
    with pytest.raises(nz.SummaryRejected):
        nz.summarize_issue(ISSUE, FakePost({"prompt": "그냥 아무 말"}), CFG)


def test_parse_output_strips_markdown_and_caps_lines():
    text = "**요약:** 하나\n- 요약: 둘\n요약: 셋\n요약: 넷\n시청자 연결: 왜"
    assert nz.parse_output(text, max_lines=2) == {"lines": ["하나", "둘"], "why": "왜"}


def test_writer_busy_detects_in_progress(tmp_path):
    q = tmp_path / "queue.jsonl"
    q.write_text('{"id":1,"status":"done"}\n{"id":2,"status":"in_progress"}\n', encoding="utf-8")
    assert nz.writer_busy(q) is True
    q.write_text('{"id":1,"status":"done"}\n', encoding="utf-8")
    assert nz.writer_busy(q) is False
    assert nz.writer_busy(tmp_path / "none.jsonl") is False


def test_summarize_all_skips_when_writer_busy_and_never_calls_asb(tmp_path):
    q = tmp_path / "queue.jsonl"
    q.write_text('{"id":2,"status":"in_progress"}\n', encoding="utf-8")
    post = FakePost(GOOD)
    res = nz.summarize_all([ISSUE], post, CFG, queue_path=q)
    assert res == [{"cluster_id": "c_p", "summary": None, "reason": "작가 작업 중이라 요약 생략"}]
    assert post.calls == []


def test_summarize_all_isolates_failures_and_unloads_model(tmp_path):
    def reply(url, payload):
        if url.endswith("/api/generate"):
            return {}
        if "짧다" not in payload["user"]:
            raise OSError("503")
        return SHORT_GOOD
    post = FakePost(reply)
    res = nz.summarize_all([ISSUE, SHORT], post, CFG, queue_path=tmp_path / "q.jsonl")
    assert res[0]["summary"] is None and "OSError" in res[0]["reason"]
    assert res[1]["summary"] is not None
    unload = post.calls[-1]
    assert unload["url"] == "http://ol:11434/api/generate"
    assert unload["payload"] == {"model": "gemma4:12b", "keep_alive": 0}


def test_summarize_all_stops_at_budget(tmp_path):
    t = {"now": 0.0}

    def reply(url, payload):
        t["now"] += 100
        return GOOD
    res = nz.summarize_all([ISSUE, ISSUE, ISSUE], FakePost(reply), CFG, queue_path=tmp_path / "q.jsonl",
                           budget_s=150, clock=lambda: t["now"])
    assert [r["summary"] is not None for r in res] == [True, True, False]
    assert "시간 예산" in res[2]["reason"]


def test_config_never_exposes_key_in_repr():
    assert "k-secret" not in repr(CFG)


def test_load_asb_env_accepts_export_prefix(tmp_path):
    p = tmp_path / ".env"
    p.write_text("export ASB_GATEWAY_URL=http://g:8000\nexport ASB_API_KEY='abc'\n", encoding="utf-8")
    assert nz.load_asb_env(p) == {"ASB_GATEWAY_URL": "http://g:8000", "ASB_API_KEY": "abc"}


def test_summary_lines_are_not_joined_into_one_number_across_lines():
    # 앞 줄 끝 '3억' + 다음 줄 첫 '5천만'이 3억5천만 하나로 합쳐지면 안 된다(원문엔 둘 다 따로 있음)
    issue = {"cluster_id": "c", "title": "예산 3억", "titles": ["예산 3억"],
             "sources": [{"name": "A", "title": "예산 3억", "snippet": "지원 5천만 " + "가" * 160}]}
    post = lambda url, payload, headers, timeout: {"prompt": "요약: 예산은 3억\n요약: 5천만 지원\n시청자 연결: 생활과 연결"}
    out = nz.summarize_issue(issue, post, nz.Config(asb_url="http://g", api_key="k"))
    assert out["lines"] == ["예산은 3억", "5천만 지원"]
