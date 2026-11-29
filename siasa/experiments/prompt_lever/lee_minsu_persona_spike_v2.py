#!/usr/bin/env python3
"""Phase 5 v2 실측: 신상 문장을 뺀 이민수 프롬프트 2안 vs 현행.

계획: plans/20261129-0822-siasa-writer-concept-lee-minsu.md (Phase 5 v2)
v1(lee_minsu_persona_spike.py) 결과: G1·G3 PASS, G2 FAIL. 원인 두 가지
  ① SYSTEM 신상("아이 교육비와 부모님 병원비")을 LoRA가 "나는 오늘도…" 일화로 옮김(sys 팔 1인칭 9)
  ② OUTLINE "우리 집" 슬롯이 "내가 가진 주택담보대출은…" 화자 가계 서술을 부름(full 팔 +6, 개인사 날조)

팔(arm) — 주제·LoRA·seeds·max_new_tokens·후처리는 v1과 같다:
  control = 현행 SYSTEM + 현행 OUTLINE (운영 배포본과 동일함을 시작 시 assert)
  v2a     = SYSTEM2 + 사연 금지·1인칭 '저' 지시 + OUTLINE2
  v2b     = SYSTEM2(지시 없음) + OUTLINE2
  SYSTEM2 = v1 SYSTEM_NEW에서 신상 문장 삭제. OUTLINE2 = "우리 집" → "여러분 집/시청자 가정"
세 팔 모두 브랜치의 가드(f6b1522 이후)로 후처리. 원본 전문(raw)을 저장해 가드가 바뀌면 GPU 없이 재채점한다.

사전등록 게이트 (생성 전 고정, 자동 GO 없음):
  G1 회귀(필수)   : 주제 단위 발행가능 v2 >= control, 퇴화 후보 v2 <= control
  G2 페르소나(목적): 옛 흔적 합계(임한수 + 할아버지 어미 + 나는/내가) v2 < control (둘 다 0이면 PASS)
  G3 몰입(보조)    : 평균 연결 비율 v2 >= control, 중반 이탈 문단·빈 1분 구간 v2 <= control
  G5 신상 일화(필수): 화자 1인칭 + 가계·신상 단어 문장 수 v2 <= control
  G4 날조(사람)    : 최종본 전문을 사람이 읽고 날조 고유명사·지어낸 개인사가 늘지 않았는지 판정
  판정 = G1·G2·G5 PASS + G3 비악화 → 'GO 후보'. 둘 다 후보면 G2 합계가 낮은 쪽, 같으면 연결 비율 높은 쪽.
  G4 사람 검수 통과 시 최종 GO

실행 (서버, gateway 컨테이너. 쓰기는 /tmp/spikeLM2 만):
  docker cp <hermes>/siasa/writer/. ai-source-builder-gateway-1:/tmp/spikeLM2/writer/
  docker cp lee_minsu_persona_spike_v2.py ai-source-builder-gateway-1:/tmp/spikeLM2/spike.py
  docker exec ai-source-builder-gateway-1 python /tmp/spikeLM2/spike.py [--topics 0] [--arms control]
  결과: /tmp/spikeLM2/out/results.jsonl, --report 요약, --rescore 저장된 raw로 재채점(GPU 없음)
GPU 안전: (주제, 팔) 호출마다 gpu_lock 직렬화 → 운영 제작이 사이사이 끼어들 수 있다.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path("/tmp/spikeLM2")
WRITER_DIR = ROOT / "writer"
OUT = ROOT / "out" / "results.jsonl"
DEPLOYED_WRITER = Path("/app/gateway/siasa/siasa_writer.py")

sys.path.insert(0, "/app")
sys.path.insert(0, str(WRITER_DIR))  # 브랜치의 새 가드가 컨테이너 배포본보다 먼저

import script_guard as sg  # noqa: E402
import quality_gate as qg  # noqa: E402
import validate as vd  # noqa: E402
import siasa_writer as sw  # noqa: E402

SEEDS = [11, 42]       # 운영 best-of-2와 동일
MAX_NEW = 5200         # 운영과 동일(분량 예산 변경 = 교란)

# 주제: 타입별 2개, 정치 제외 생활경제·사회현상
TOPICS = [
    ("A", "다음 달부터 바뀌는 전기요금 누진 구간, 우리 집 고지서는 얼마나 달라질까"),
    ("A", "내년 기초연금 인상, 우리 부모님은 한 달에 얼마 더 받나"),
    ("B", "주택담보대출 금리 석 달 추이, 우리 집 이자 부담은"),
    ("B", "신선식품 물가 상승, 장바구니 체감은 왜 발표보다 클까"),
    ("C", "황혼 육아가 늘어나는 이유, 손주 돌보는 부모님의 노후"),
    ("C", "일인가구 천만 시대, 혼자 사는 부모님이 늘어나는 이유"),
]

# === 후보 프롬프트 (GO일 때만 siasa_writer.py로 이식) ===
_SYSTEM2_HEAD = (
    "당신은 시사 베테랑 채널의 이민수 작가입니다. 주어진 주제로 5070 시니어 대상 "
    "생활경제·사회현상 유튜브 내레이션 대본을 작성합니다. 정치는 다루지 않습니다. "
    "정보는 '~입니다', 공감은 '~거든요', '~죠'로 씁니다. 사실 기반 분석, 생생한 장면으로 여는 도입, "
    "쉬운 말 변환, 한글 숫자 표기를 지키고, 면책 문구는 쓰지 않습니다. "
)
_PERSONA_RULE = (
    "화자 자신의 사연이나 신상은 지어내지 않고, 장면은 시청자 가정을 예로 듭니다. "
    "1인칭은 '저'를 씁니다. "
)
SYSTEM_V2A = _SYSTEM2_HEAD + _PERSONA_RULE + sw.SLEN_GUIDE
SYSTEM_V2B = _SYSTEM2_HEAD + sw.SLEN_GUIDE
OUTLINE_NEW = [
    "가장 생생한 생활 장면으로 여는 도입(시청자 가정을 예로, '~했다고 해볼게요')",
    "그 장면이 현실이 된 이유와 핵심 숫자 하나",
    "시청자가 품을 중심 질문 하나 던지기",
    "질문에 대한 답의 첫 번째 조각과 '그럼 여러분 집은?'에 답하는 한 줄",
    "답의 두 번째 조각과 시청자 가정에 주는 의미",
    "답의 세 번째 조각과 시청자 가정에 주는 의미",
    "비슷한 과거 사례나 해외 비교",
    "여기까지 정리하며 시청자에게 건네는 확인 질문",
    "다른 뉴스에서 듣기 어려운 이 영상만의 관점 하나",
    "도입 장면 속 그 가정으로 돌아가 생기는 변화",
    "시청자 가정의 가계와 일상에 미치는 영향",
    "지금 판단할 때 기준이 되는 한 가지",
    "지금 할 수 있는 일 세 가지",
    "세 가지 할 일을 영상 처음의 비유로 묶어 정리",
    "그 비유로 닫는 짧은 마무리",
]
assert len(OUTLINE_NEW) == len(sw.OUTLINE) == 15
assert "우리 집" not in "".join(OUTLINE_NEW)
assert "병원비" not in SYSTEM_V2A + SYSTEM_V2B and "교육비" not in SYSTEM_V2A + SYSTEM_V2B


def build_user_new(topic: str, min_chars: int = 4500) -> str:
    """현행 build_user_prompt와 같은 틀, 흐름만 OUTLINE_NEW로 교체."""
    flow = "\n".join(f"{i+1}) {s}" for i, s in enumerate(OUTLINE_NEW))
    return (
        f"주제: {topic}\n\n"
        f"이 주제로 시사베테랑 대본을 작성하되, 아래 흐름을 모두 충분히 길고 깊게 풀어 "
        f"전체 본문이 {sw._kor_num(min_chars)} 이상이 되게 작성해 주세요. "
        "각 단락마다 구체적 수치(한글로), 사례, 일상 비유를 넣고 절대 요약하지 마세요.\n" + flow + "\n"
        + sw.SLEN_GUIDE + "\n"
    )


def arm_prompt(arm: str, topic: str) -> dict[str, str]:
    if arm == "control":
        return {"system": sw.SYSTEM, "user": sw.build_user_prompt(topic)}
    if arm == "v2a":
        return {"system": SYSTEM_V2A, "user": build_user_new(topic)}
    if arm == "v2b":
        return {"system": SYSTEM_V2B, "user": build_user_new(topic)}
    raise ValueError(arm)


ARMS = ["control", "v2a", "v2b"]
CANDIDATE_ARMS = ["v2a", "v2b"]


def assert_control_matches_deployed() -> None:
    """control 팔이 운영 배포본 프롬프트와 같은지 확인(교란 방지)."""
    spec = importlib.util.spec_from_file_location("deployed_writer", DEPLOYED_WRITER)
    dep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dep)
    t = TOPICS[0][1]
    assert dep.SYSTEM == sw.SYSTEM, "control SYSTEM != 운영 배포본"
    assert dep.build_user_prompt(t) == sw.build_user_prompt(t), "control user != 운영 배포본"


# ---------- 생성 ----------

def generate(prompt: dict[str, str]) -> list[str]:
    import httpx
    from gateway.config import get_settings
    from gateway.queue.connection import get_redis
    # 배포 게이트웨이(PR #71 이후)와 같은 방식: 짧은 리스 + 하트비트 갱신
    from gateway.queue.gpu_lock import GPU_LEASE_SECONDS, WRITER_HTTP_TIMEOUT_SECONDS, gpu_lock

    settings, redis = get_settings(), get_redis()
    payload = {**prompt, "seeds": SEEDS, "max_new_tokens": MAX_NEW}
    with gpu_lock(redis, lease_seconds=GPU_LEASE_SECONDS, wait_seconds=600):
        resp = httpx.post(f"{settings.writer_url}/generate", json=payload,
                          timeout=WRITER_HTTP_TIMEOUT_SECONDS)
        resp.raise_for_status()
        data = resp.json()
    if not data.get("candidates"):
        raise RuntimeError(f"no candidates: {str(data.get('error'))[:400]}")
    return data["candidates"]


# ---------- 측정 ----------

_GRANDPA = vd.BANNED["할아버지 말투"]
_POLITICS = vd.BANNED["정치"]
_EMPTY_WIN_RE = re.compile(r"연결 문장이 없는 1분 구간 (\d+)개")
_LONG_RE = re.compile(r"(\d+)자 초과 (\d+)문장")
# 옛 면책 잔존 측정용(가드 정규식과 분리: v1과 같은 단어 기준이라 비교 가능)
_LEGACY_DISC_RE = re.compile(
    r"전문가[는가] 아닙|자료를 바탕으로 정리한 것|판단은 여러분|밝혀둡니다|투자 권유가 아닙|투자를 권유"
)
_SENT_RE = re.compile(r"[^.!?\n]+[.!?]?")
_SELF_RE = re.compile(r"(?:^|[\s,])(?:나는|내가|나도|저는|제가|저도)\s")
_HOUSEHOLD_RE = re.compile(r"살고|살아가|대출|월급|실수령|연봉|교육비|병원비|치료비|아이|부모님|우리 집|송파|강남|아파트")


def self_story(text: str) -> list[str]:
    """화자 1인칭 + 가계·신상 단어가 같은 문장에 있는 문장(지어낸 개인사 후보)."""
    return [m.group(0).strip() for m in _SENT_RE.finditer(text)
            if _SELF_RE.search(" " + m.group(0)) and _HOUSEHOLD_RE.search(m.group(0))]


def tail_trace(raw: str) -> dict:
    """가드가 꼬리에서 무엇을 지웠는지 기록(꼬리 정규식 후속 수정의 입력 자료)."""
    cleaned = sg._clean(raw) if hasattr(sg, "_clean") else raw
    removed_ritual = " | ".join(sg.removed_tail_ritual(cleaned))
    idx, anchor = sg._first_anchor(cleaned)
    return {
        "raw_tail": raw[-400:],
        "anchor": anchor,
        "cut_after_anchor": cleaned[idx:].strip()[:400] if idx != -1 else "",
        "removed_ritual": removed_ritual,
    }


def measure(raw: str, typ: str) -> dict:
    final = sg.ensure_closing(raw)
    story = self_story(final)
    v = vd.validate(final, typ)
    q = qg.quality_review(final)
    mid_dropout = sum(1 for r in v["paragraphs"]
                      if "이탈위험" in r["flags"] and 0.15 < r["pos"] < 0.65)
    empty = sum(int(m.group(1)) for e in v["errors"] for m in [_EMPTY_WIN_RE.search(e)] if m)
    long_n = sum(int(m.group(2)) for e in v["errors"] for m in [_LONG_RE.search(e)] if m)
    return {
        "chars": len(final),
        "publishable": sg.is_publishable(final),
        "degenerate": sg.detect_degenerate(final),
        "imhansu": final.count("임한수"),
        "grandpa": sum(final.count(w) for w in _GRANDPA),
        "first_person": len(vd.FIRST_PERSON_RE.findall(final)),
        "politics": [w for w in _POLITICS if w in final],
        "legacy_disclaimer": len(_LEGACY_DISC_RE.findall(final)),
        "connect_ratio": v["metrics"].get("connect_ratio", 0.0),
        "mid_dropout": mid_dropout,
        "empty_windows": empty,
        "long_sentences": long_n,
        "validate_errors": v["errors"],
        "closing_ok": q["closing"]["ok"],
        "blocklist": q["blocklist"],
        "avg_slen": q["features"]["avg_slen"],
        "self_story": len(story),
        "self_story_text": story,
        "tail": tail_trace(raw),
        "final": final,
        "raw": raw,
    }


# ---------- 실행·저장 ----------

def load_done() -> set[tuple[int, str]]:
    if not OUT.exists():
        return set()
    return {(r["topic_idx"], r["arm"]) for r in map(json.loads, OUT.read_text().splitlines())}


def run(topic_idx: list[int], arms: list[str]) -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    done = load_done()
    for ti in topic_idx:
        typ, topic = TOPICS[ti]
        for arm in arms:
            if (ti, arm) in done:
                print(f"skip topic={ti} arm={arm} (이미 있음)", flush=True)
                continue
            t0 = time.time()
            cands = generate(arm_prompt(arm, topic))
            best, best_pub = sw.pick_best(cands)
            rec = {"topic_idx": ti, "type": typ, "topic": topic, "arm": arm,
                   "secs": round(time.time() - t0), "best_publishable": best_pub,
                   "best_chars": len(best),
                   "cands": [{"seed": s, **measure(c, typ)} for s, c in zip(SEEDS, cands)]}
            with OUT.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"done topic={ti}({typ}) arm={arm} {rec['secs']}s "
                  f"best_pub={best_pub} chars={[c['chars'] for c in rec['cands']]}", flush=True)


# ---------- 요약·게이트 ----------

def _agg(recs: list[dict], arm: str) -> dict:
    rs = [r for r in recs if r["arm"] == arm]
    cs = [c for r in rs for c in r["cands"]]
    if not cs:
        return {}
    s = lambda k: sum(c[k] for c in cs)  # noqa: E731
    return {
        "topics": len(rs), "cands": len(cs),
        "topic_pub": sum(r["best_publishable"] for r in rs),
        "cand_pub": s("publishable"), "degenerate": s("degenerate"),
        "imhansu": s("imhansu"), "grandpa": s("grandpa"), "first_person": s("first_person"),
        "politics": sum(len(c["politics"]) for c in cs),
        "legacy_disclaimer": s("legacy_disclaimer"),
        "connect_ratio": round(st.mean(c["connect_ratio"] for c in cs), 3),
        "mid_dropout": s("mid_dropout"), "empty_windows": s("empty_windows"),
        "long_sentences": s("long_sentences"),
        "chars_mean": round(st.mean(c["chars"] for c in cs)),
        "avg_slen": round(st.mean(c["avg_slen"] for c in cs), 1),
        "closing_ok": s("closing_ok"),
        "self_story": s("self_story"),
    }


def _persona(a: dict) -> int:
    """옛 페르소나 흔적 합계: 임한수 + 할아버지 어미 + 나는/내가."""
    return a["imhansu"] + a["grandpa"] + a["first_person"]


def gates(c: dict, t: dict) -> dict[str, bool]:
    return {
        "G1": t["topic_pub"] >= c["topic_pub"] and t["degenerate"] <= c["degenerate"],
        "G2": _persona(t) < _persona(c) or _persona(c) == _persona(t) == 0,
        "G3": t["connect_ratio"] >= c["connect_ratio"] and t["mid_dropout"] <= c["mid_dropout"]
              and t["empty_windows"] <= c["empty_windows"],
        "G5": t["self_story"] <= c["self_story"],
    }


def report() -> None:
    recs = [json.loads(line) for line in OUT.read_text().splitlines()]
    aggs = {a: _agg(recs, a) for a in ARMS}
    keys = list(next(v for v in aggs.values() if v).keys())
    print(f"{'metric':>18} " + " ".join(f"{a:>9}" for a in ARMS))
    for k in keys:
        print(f"{k:>18} " + " ".join(f"{str(aggs[a].get(k, '-')):>9}" for a in ARMS))
    c = aggs["control"]
    for arm in CANDIDATE_ARMS:
        if not aggs[arm] or not c or aggs[arm]["topics"] != c["topics"]:
            print(f"{arm}: 주제 수가 control과 달라 게이트 판정 보류")
            continue
        g = gates(c, aggs[arm])
        print(f"{arm} vs control: " + " ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in g.items())
              + " | G4(날조)=사람 검수 필요 — 자동 GO 아님")
    print("\n--- 화자 신상 일화 문장(G4 검수 입력) ---")
    for r in recs:
        for cd in r["cands"]:
            for line in cd.get("self_story_text", []):
                print(f"[t{r['topic_idx']} {r['arm']} s{cd['seed']}] {line[:120]}")
    print("\n--- 꼬리 제거 기록 ---")
    for r in recs:
        for cd in r["cands"]:
            rm = cd["tail"]["removed_ritual"]
            if rm:
                print(f"[t{r['topic_idx']} {r['arm']} s{cd['seed']}] {rm[:200]!r}")


def rescore() -> None:
    """저장된 raw를 현재 가드·측정으로 다시 채점(GPU 없음). 원본은 .bak로 남긴다."""
    recs = [json.loads(line) for line in OUT.read_text().splitlines()]
    OUT.with_suffix(".jsonl.bak").write_text(OUT.read_text())
    for r in recs:
        r["cands"] = [{"seed": c["seed"], **measure(c["raw"], r["type"])} for c in r["cands"]]
    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topics", default=",".join(str(i) for i in range(len(TOPICS))))
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--report", action="store_true", help="생성 없이 요약만")
    ap.add_argument("--rescore", action="store_true", help="저장된 raw로 재채점 후 요약(GPU 없음)")
    a = ap.parse_args(argv)
    if a.rescore:
        rescore()
        report()
        return
    if a.report:
        report()
        return
    assert_control_matches_deployed()
    arms = a.arms.split(",")
    assert all(x in ARMS for x in arms), arms
    run([int(x) for x in a.topics.split(",")], arms)
    report()


if __name__ == "__main__":
    main()
