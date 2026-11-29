"""시사 베테랑 대본 검증 + 몰입 진단 (이민수 컨셉, 2026-11-29 지침).

사용법: python3 validate.py 대본.txt [A|B|C] [필수어1,필수어2,...]
종료 코드: 0 = 통과, 1 = 실패 항목 있음.

지침 원본 스크립트를 순수 함수 validate()로 옮겼다. 판정 기준은 원본과 같고, 다른 점은 둘뿐이다.
- 면책: 새 지침은 대본 안 면책을 두지 않으므로 "밝혀둡니다"가 있으면 실패(원본: 정확히 1회)
- 긴 문장 예외(면책 문장) 제거

첫 15초 장면, 중심 질문, 꿰는 실, 관점, 질문 회수는 사람이 판단한다(질문 목록만 뽑는다).
"""
from __future__ import annotations

import itertools
import re
import statistics
import sys
from typing import Any

CLOSING_PENULT = "저 이민수, 다음에도 우리 생활에 꼭 필요한 이야기 들고 찾아올게요."
CLOSING_LAST = "복잡한 세상, 같이 제대로 읽어가요."
SENTENCE_LIMIT = {"A": 25, "B": 60, "C": 40}
MIN_CHARS, MAX_CHARS = 4000, 6000

BANNED: dict[str, list[str]] = {
    "신뢰도 저하": ["전문가는 아닙", "확신이 없", "긴장됩니다", "주의할 점도 같이"],
    "가르치는 톤·과잉": ["알려드리겠습니다", "정말 충격", "대단하세요"],
    "투자 권유": ["사세요", "파세요", "매수하", "매도하", "수익 보장"],
    "할아버지 말투": ["더군요", "구먼", "갑시다", "합시다", "란 말입니다", "하는 법입니다", "나 이민수"],
    "정치": ["여당", "야당", "국민의힘", "더불어민주당", "대선", "총선", "탄핵", "진보", "보수 진영", "정쟁"],
}
ENDING_CAP = {"고요": 6, "거든요": 6, "셈이죠": 3, "셈이에요": 3, "라고요": 3, "다고요": 3, "랍니다": 3}
TODO_ORDER = ("첫째", "둘째", "셋째", "넷째", "다섯째")

CONNECT_WORDS = ("내 ", "우리", "부모님", "혹시", "여러분", "세요")
NUM_RE = re.compile(
    r"(일|이|삼|사|오|육|칠|팔|구|십|백|천|만|억|조)+\s?(명|원|개|퍼센트|배|일|월|년|시간|곳|건|만|억|조|분)"
)
ORG_RE = re.compile(r"(은행|생명|보험|위원회|감독원|보안원|협회|공사|공단|통계청|정부|부처|센터|연구원|재단)")
FIRST_PERSON_RE = re.compile(r"(^|[\s.,])(나는|내가)\s", re.M)

HEAD_CHARS = 80        # 첫 15초
WINDOW_CHARS = 300     # 약 1분
MIN_PARA_SENTS = 4
DROPOUT_RATIO = 0.10
TOTAL_CONNECT_TARGET = 0.18
MIN_SHORT_SENTS = 5
SHORT_SENT_CHARS = 10


def is_question(s: str) -> bool:
    return s.endswith("?") or s.endswith("까요.")


def is_connect(s: str) -> bool:
    return is_question(s) or any(w in s for w in CONNECT_WORDS)


def is_fact(s: str) -> bool:
    return bool(NUM_RE.search(s) or ORG_RE.search(s))


_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _sentences(par: str) -> list[str]:
    """줄과 문장 끝(. ! ?)으로 나눈 문장 목록. LoRA는 한 줄에 여러 문장을 쓴다."""
    return [s.strip() for ln in par.split("\n") for s in _SENT_SPLIT_RE.split(ln) if s.strip()]


def _ending(s: str) -> str:
    s = s.rstrip(".?!")
    return s[-2:] if len(s) >= 2 else s


def _check_format(text: str, lines: list[str], body: list[str], typ: str,
                  required: list[str], errors: list[str]) -> int:
    chars = len(text.replace("\n", ""))
    if not MIN_CHARS <= chars <= MAX_CHARS:
        errors.append(f"분량 {chars}자 (4,000~6,000)")
    if re.search(r"\d", text):
        errors.append("아라비아 숫자 있음")
    if re.search(r"[()\[\]{}]", text):
        errors.append("괄호 있음")
    if "·" in text:
        errors.append("중점 있음")
    if "---" in text:
        errors.append("구분선 있음")
    if re.search(r"[A-Za-z]", text):
        errors.append(f"영문 있음: {sorted(set(re.findall(r'[A-Za-z]+', text)))}")
    limit = SENTENCE_LIMIT[typ]
    over = [ln for ln in body if len(ln) > limit]
    if over:
        errors.append(f"{limit}자 초과 {len(over)}문장: {over[:3]}")
    if lines[-2] != CLOSING_PENULT:
        errors.append("클로징 첫 줄 불일치")
    if lines[-1] != CLOSING_LAST:
        errors.append("클로징 마지막 줄 불일치")
    if "밝혀둡니다" in text:
        errors.append("대본 안 면책 문구 있음 (면책은 설명란 고정 문구)")
    return chars


def _check_banned(text: str, required: list[str], errors: list[str]) -> None:
    for kind, words in BANNED.items():
        hit = [w for w in words if w in text]
        if hit:
            errors.append(f"{kind}: {hit}")
    if FIRST_PERSON_RE.search(text):
        errors.append("할아버지 말투: 1인칭 나는/내가")
    missing = [r for r in required if r not in text]
    if missing:
        errors.append(f"필수 고유명사·수치 누락: {missing}")


def _check_head(body: list[str], warns: list[str]) -> None:
    head, acc = [], 0
    for ln in body:
        head.append(ln)
        acc += len(ln)
        if acc >= HEAD_CHARS:
            break
    markers = ("해볼게요", "받았다고", "라고 해")
    if not any(is_question(s) or any(m in s for m in markers) for s in head):
        warns.append("첫 15초에 장면 재현이나 질문이 없음 (직접 확인)")


def _check_paragraphs(paras: list[str], chars: int, errors: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cum, mid_low = 0, 0
    for par in paras:
        ss = _sentences(par)
        if not ss:
            continue
        cum += sum(len(s) for s in ss)
        pos = cum / chars if chars else 0.0
        conn = sum(is_connect(s) for s in ss) / len(ss)
        fact = sum(is_fact(s) for s in ss) / len(ss)
        flags = []
        if conn < DROPOUT_RATIO and len(ss) >= MIN_PARA_SENTS:
            flags.append("이탈위험")
            if 0.15 < pos < 0.65:
                mid_low += 1
        if fact > 0.5 and len(ss) >= MIN_PARA_SENTS:
            flags.append("정보과밀")
        rows.append({"pos": pos, "n": len(ss), "connect": conn, "fact": fact,
                     "first": ss[0][:22], "flags": flags})
    if mid_low:
        errors.append(f"중반(15~65%) 이탈 위험 문단 {mid_low}개: 중심 질문과 확인 질문 보강")
    return rows


def _check_windows(body: list[str], errors: list[str]) -> None:
    win, acc, gap = [], 0, 0
    for s in body:
        win.append(s)
        acc += len(s)
        if acc >= WINDOW_CHARS:
            if not any(is_connect(x) for x in win):
                gap += 1
            win, acc = [], 0
    if gap:
        errors.append(f"연결 문장이 없는 1분 구간 {gap}개")


def _check_rhythm(body: list[str], errors: list[str]) -> dict[str, Any]:
    for end, cap in ENDING_CAP.items():
        n = sum(s.rstrip(".?!").endswith(end) for s in body)
        if n > cap:
            errors.append(f'어미 "~{end}" {n}회 ({cap}회 이하)')
    ends = [_ending(s) for s in body]
    run = max((len(list(g)) for _, g in itertools.groupby(ends)), default=0)
    if run >= 4:
        errors.append(f"같은 어미 {run}연속")
    short = [s for s in body if len(s.replace(" ", "")) <= SHORT_SENT_CHARS]
    if len(short) < MIN_SHORT_SENTS:
        errors.append("짧은 끊는 문장 5개 미만")
    sd = statistics.pstdev([len(s) for s in body]) if body else 0.0
    return {"short_sentences": len(short), "length_stdev": round(sd, 1)}


def validate(text: str, typ: str = "A", required: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    """대본 형식 검사 + 몰입 진단. ok=False면 errors에 실패 항목이 있다."""
    typ = typ if typ in SENTENCE_LIMIT else "A"
    text = text.strip()
    required = [r for r in required if r]
    errors: list[str] = []
    warns: list[str] = []
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if len(lines) < 3:
        return {"ok": False, "errors": ["대본이 너무 짧음 (본문 + 클로징 2줄 필요)"], "warns": [],
                "paragraphs": [], "questions": [], "metrics": {"chars": len(text)}}
    body = _sentences("\n".join(lines[:-2]))  # 클로징 제외, 문장 단위
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]

    chars = _check_format(text, lines, body, typ, required, errors)
    _check_banned(text, required, errors)
    _check_head(body, warns)
    rows = _check_paragraphs(paras, chars, errors)
    _check_windows(body, errors)
    total_conn = sum(is_connect(s) for s in body) / len(body)
    if total_conn < TOTAL_CONNECT_TARGET:
        warns.append("전체 연결 비율이 낮음")
    rhythm = _check_rhythm(body, errors)
    n_todo = sum(o in text for o in TODO_ORDER)
    if n_todo > 3:
        errors.append(f"할 일 {n_todo}개 (귀로 기억할 덩어리 3개 이하)")
    metrics = {"chars": chars, "connect_ratio": round(total_conn, 3), **rhythm}
    return {"ok": not errors, "errors": errors, "warns": warns, "paragraphs": rows,
            "questions": [s for s in body if is_question(s)], "metrics": metrics}


def format_report(r: dict[str, Any]) -> str:
    """사람이 읽는 리포트 텍스트(CLI 출력·.review.txt 공용)."""
    out = ["[문단별 몰입 지표]  위치 | 문장 | 연결비율 | 정보문장비율 | 첫 문장"]
    for row in r["paragraphs"]:
        flag = "".join(f" {f}" for f in row["flags"])
        out.append(f"  {row['pos']:4.0%} | {row['n']:3d} | {row['connect']:5.0%} | "
                   f"{row['fact']:5.0%} | {row['first']}{flag}")
    m = r["metrics"]
    if "connect_ratio" in m:
        out.append(f"\n전체 연결 비율 {m['connect_ratio']:.0%}  (목표 18% 이상)")
        out.append(f"짧은 문장(10자 이하) {m['short_sentences']}개, 문장 길이 표준편차 {m['length_stdev']}")
    out.append(f"\n[던진 질문 {len(r['questions'])}개: 각각 뒤에서 답했는지 확인]")
    out.extend(f"  - {q}" for q in r["questions"])
    out.append("\n=== 실패 ===" if r["errors"] else "\n=== 통과 ===")
    out.extend(f" ERROR: {e}" for e in r["errors"])
    out.extend(f" WARN: {w}" for w in r["warns"])
    return "\n".join(out)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    text = open(argv[1], encoding="utf-8").read()
    typ = argv[2] if len(argv) > 2 else "A"
    required = argv[3].split(",") if len(argv) > 3 else []
    r = validate(text, typ, required)
    print(format_report(r))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
