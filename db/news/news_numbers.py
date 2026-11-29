"""요약 숫자 게이트: 요약에 나온 숫자가 원문(RSS 제목·요약문)에 있는지 값으로 대조한다.

한국어 숫자는 2단 구조로 읽는다: 천·백·십 묶음을 더한 뒤 그 묶음 전체에 만·억·조를 곱한다.
  `1천5백만` = (1천+5백)×만 = 15,000,000 / `2천3백억` = 2300억 / `1억 2천만` = 1.2억 / `1만5000` = 15,000
값은 Decimal로 계산해서 `9.7억` = `9억 7000만`처럼 소수 표기도 정확히 맞춘다.

값으로 확인할 수 없는 표기는 보수적으로 거부한다(날조를 통과시키느니 요약을 버린다):
- 한글 수사는 값을 계산하지 않는다. 수사 모양의 묶음(`오만`, `삼억`, `천 억`, `수천억`, `삼천오백만`)과
  고유어 수사+단위(`다섯 명`, `열 곳`)는 **원문에 같은 묶음이 그대로** 있어야 통과(공백 차이만 무시).
  수사 모양 판정은 '목록에 있는 모양만'이 아니라 한국어 수사 문법(천>백>십, 조>억>만 순서) 전체로 하고,
  뒤에 단위·조사·공백이 올 때만 수사로 본다(`조사`·`만들다`·`조치`·`백화점`은 수사가 아님).
  흔한 어휘가 걸리면(`구조를`) 그 요약만 버려진다(안전 방향).
- 숫자+한글 수사 혼용(`3천오백만`), 붙어 있는데 단위가 커지는 표기(`5만3억`): 해석 불가 → 요약 거부, 원문에선 무시
- 공백을 사이에 둔 숫자는 뒤 숫자에 단위가 있거나(`1만 5천`), 앞 숫자가 만·억·조로 끝나고 뒤가 정수일 때만
  (`1만 5000`) 합친다. `5천 3건`·`1만 4.3%`·`1만 3%`는 따로 읽는다.

원문에 없는 숫자가 하나라도 있으면 그 요약은 쓰지 않는다(다이제스트는 제목·링크만 남김).
`siasa/writer/numeric_gate.py`는 TTS용 한글 수치 중심이라 뉴스 요약에는 이 정규화기를 따로 쓴다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

_SMALL = {"천": 1000, "백": 100, "십": 10}
_BIG = {"조": 10**12, "억": 10**8, "만": 10**4}
_INF = 10**30
# 원자: 숫자 + (천|백|십)? + (조|억|만)?  예: 1천, 5백만, 202조, 3000
_ATOM = re.compile(r"(\d[\d,]*(?:\.\d+)?)(?:\s*(?=[천백십조억만]))?([천백십])?([조억만])?")
# 한글 수사: 수사 글자 묶음(최대 연속) → 한국어 수사 문법에 맞는 앞부분 + 뒤에 단위·조사·공백 → 수사로 본다
_HANGUL_RUN = re.compile(r"[일이삼사오육칠팔구십백천만억조수몇]+")
_UNIT_CHARS = set("십백천만억조")
_D, _L = "[일이삼사오육칠팔구]", "[일이삼사오육칠팔구수몇]"
# 천·백·십 묶음. 일의 자리 숫자는 십 뒤에만 온다(`이십오`). `백사`(백사장)·`백일`은 수사로 보지 않는다.
_P_TEN = rf"{_L}?십{_D}?"
_P_SMALL = rf"(?:{_L}?천(?:{_L}?백)?(?:{_P_TEN})?|{_L}?백(?:{_P_TEN})?|{_P_TEN})"
_P_ANY = rf"(?:{_P_SMALL}|{_L})?"
_HANGUL_GRAMMAR = re.compile(rf"(?:{_P_ANY}조)?(?:{_P_ANY}억)?(?:{_P_ANY}만)?(?:{_P_SMALL})?")
_BARE_DIGIT = re.compile(_L)
# 수사 뒤에 올 수 있는 것: 조사(바로 OK) 또는 단위(단위 뒤가 낱말 끝·조사일 때만: `조개류`·`천장서`는 수사 아님).
# '대'는 '구조대' 오탐이 커서 뺐다.
_PARTICLES = set("이가을를은는에의도와과로씩쯤만")
_COUNTERS = ("달러", "마리", "유로", "위안", "가구", "개월", "차례", "가지", "군데",
             "명", "원", "개", "건", "곳", "배", "위", "년", "달", "여", "번", "차", "채", "척", "권", "톤",
             "평", "주", "세", "살", "표", "장", "점", "회", "층", "호", "분", "초", "엔")
_NATIVE_WORD = "한|두|세|네|석|넉|서|너|다섯|여섯|일곱|여덟|아홉|열|스무|스물|서른|마흔|쉰|예순|일흔|여든|아흔"
_NATIVE_COUNTER = "명|개|곳|건|채|대|차례|번|가지|살|달|해|척|마리|권|군데|가구|개월|시간|주일"
# 고유어 수사 + 단위(`다섯 명`, `열두 곳`). 단위 뒤는 낱말 끝이거나 조사.
# 붙여 쓴 `대`·`해`는 `세대`·`열대`·`서해` 오탐이 커서 띄어 쓴 경우만 본다.
_NATIVE = re.compile(
    rf"(?<![가-힣])(?:{_NATIVE_WORD})(?:\s*(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉))?"
    rf"(?:\s+(?:{_NATIVE_COUNTER})|(?!대|해)(?:{_NATIVE_COUNTER}))"
    r"(?=[이가을를은는에의도와과로씩쯤만]|[^가-힣]|$)"
)


@dataclass
class _Num:
    """한 숫자를 왼쪽부터 쌓는다. total=닫힌 만·억·조 묶음 합, seg=아직 단위가 안 붙은 천·백·십 묶음."""
    start: int
    end: int
    total: Decimal = Decimal(0)
    seg: Decimal = Decimal(0)
    seg_open: bool = False
    last_small: int = _INF
    last_big: int = _INF
    invalid: bool = False

    def can_take(self, small: int, big: int | None) -> bool:
        if self.seg_open and small >= self.last_small:      # 묶음 안에서는 천 > 백 > 십 > 1 순서
            return False
        return big is None or big < self.last_big            # 만·억·조는 작아지는 순서

    def take(self, number: Decimal, small: int, big: int | None) -> None:
        self.seg += number * small
        self.seg_open, self.last_small = True, small
        if big is not None:
            self.total += self.seg * big
            self.seg, self.seg_open, self.last_small, self.last_big = Decimal(0), False, _INF, big

    @property
    def value(self) -> Decimal | None:
        return None if self.invalid else self.total + self.seg


def _numbers(text: str) -> list[tuple[str, Decimal | None]]:
    """아라비아 숫자 표기 → (원문 표기, 값). 값이 None이면 해석 불가."""
    out: list[_Num] = []
    for m in _ATOM.finditer(text):
        number = Decimal(m.group(1).replace(",", ""))
        small, big = _SMALL.get(m.group(2) or "", 1), _BIG.get(m.group(3) or "")
        cur = out[-1] if out else None
        gap = text[cur.end:m.start()] if cur else None
        unitless = m.group(2) is None and m.group(3) is None
        spaced_ok = not (unitless and (cur is None or cur.seg_open or "." in m.group(1)
                                       or text.startswith("%", m.end())))
        if cur is not None and gap is not None and gap.strip() == "":
            if not cur.invalid and (gap == "" or spaced_ok) and cur.can_take(small, big):
                cur.take(number, small, big)
                cur.end = m.end()
                continue
            if gap == "":                       # 붙어 있는데 규칙을 어김(예: 5만3억) → 한 덩어리 해석 불가
                cur.invalid, cur.end = True, m.end()
                continue
        num = _Num(start=m.start(), end=m.end())
        num.take(number, small, big)
        out.append(num)
    for num in out:                             # 숫자 바로 뒤에 한글 수사가 붙으면(3천오백만) 해석 불가
        run = _HANGUL_RUN.match(text, num.end)
        rest = run.group(0) if run else ""
        rest = rest[1:] if rest.startswith("일") else rest       # `24일만에`의 '일'은 날짜 단위
        if rest and rest != "만" and _UNIT_CHARS & set(rest):    # 남은 `만`은 조사(`만에`)일 수 있다
            num.invalid, num.end = True, run.end()
    return [(text[n.start:n.end].strip(), n.value) for n in out]


def _is_hangul(ch: str) -> bool:
    return "가" <= ch <= "힣"


def _boundary(rest: str) -> bool:
    """수사 바로 뒤(rest)가 낱말 끝·조사·(단위 + 낱말 끝/조사)인가."""
    if not rest or not _is_hangul(rest[0]):
        return True
    if rest[0] == "만":                      # 조사 '만'(천 명만)은 뒤가 낱말 끝·조사일 때만. `조만간`은 아님
        nxt = rest[1:2]
        return not nxt or not _is_hangul(nxt) or nxt in _PARTICLES
    if rest[0] in _PARTICLES:
        return True
    for counter in _COUNTERS:
        if rest.startswith(counter):
            nxt = rest[len(counter):len(counter) + 1]
            return not nxt or not _is_hangul(nxt) or nxt in _PARTICLES
    return False


def _numeral_prefix(run: str, after: str) -> tuple[str, bool] | None:
    """수사 글자 묶음에서 수사로 볼 앞부분과 단위 포함 여부. 수사가 아니면 None. after=묶음 뒤 텍스트."""
    for size in range(len(run), 0, -1):
        head = run[:size]
        rest = run[size:] + after
        if not _boundary(rest):
            continue
        if size == 1 and rest and _is_hangul(rest[0]) and rest[0] not in _PARTICLES:
            continue        # 한 글자 단위에 단위 글자가 붙으면(`조명`·`천장`·`조권`) 일반 낱말로 본다
        has_unit = bool(_UNIT_CHARS & set(head))
        if (has_unit and _HANGUL_GRAMMAR.fullmatch(head)) or (size == 1 and _BARE_DIGIT.fullmatch(head)):
            return head, has_unit
    return None


def _hangul_numerals(text: str) -> list[str]:
    """한글 수사 묶음의 비교 키(공백 제거). 공백으로 이어진 수사 조각(`천 억`, `삼 천`)은 한 묶음으로 본다.

    낱말 중간(`가구만`)이나 숫자 바로 뒤(`3천오백만`, 이건 _numbers가 해석 불가로 처리)에 붙은 묶음은 제외.
    `만` 한 글자는 `만에`·`만큼`과 구별할 수 없어 수사로 보지 않는다.
    """
    pieces: list[tuple[int, int, str, bool]] = []
    for m in _HANGUL_RUN.finditer(text):
        before = text[m.start() - 1] if m.start() else ""
        if before and (_is_hangul(before) or before.isdigit()):
            continue
        found = _numeral_prefix(m.group(0), text[m.end():m.end() + 4])
        if found:
            head, has_unit = found
            pieces.append((m.start(), m.start() + len(head), head, has_unit))
    groups: list[list] = []
    for start, end, head, has_unit in pieces:
        if groups and text[groups[-1][1]:start].strip() == "":
            groups[-1][1], groups[-1][2], groups[-1][3] = end, groups[-1][2] + head, groups[-1][3] or has_unit
        else:
            groups.append([start, end, head, has_unit])
    keys = [g[2] for g in groups if g[3] and g[2] != "만"]
    keys += [re.sub(r"\s+", "", m.group(0)) for m in _NATIVE.finditer(text)]
    return keys


def extract_values(text: str) -> set[Decimal]:
    """텍스트에 나온 숫자 값의 집합(해석 불가 표기는 빠진다)."""
    return {value for _, value in _numbers(text) if value is not None}


def unsupported_numbers(summary: str, source: str) -> list[str]:
    """요약에 있으나 원문으로 확인되지 않는 숫자 표기 목록(아라비아 숫자 → 한글 수사 순)."""
    allowed = extract_values(source)
    bad = [raw for raw, value in _numbers(summary) if value is None or value not in allowed]
    source_runs = set(_hangul_numerals(source))
    return bad + [run for run in _hangul_numerals(summary) if run not in source_runs]
