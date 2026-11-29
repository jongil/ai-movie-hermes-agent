# db/news: 뉴스 수집 (결정론, LLM 없음)

언론사 RSS를 모아 같은 사건끼리 묶어 두는 저장소다. 요약·슬랙 다이제스트(Phase 2)와
온디맨드 검색(Phase 3)이 이 데이터를 쓴다. 계획: 루트 `plans/20261129-0848-hermes-news-research-agent.md`.

## 구성

| 파일 | 역할 |
|------|------|
| `sources.json` | 소스 목록 `{id, name, url, field, leaning}`. 진보·보수·통신·경제지·방송 균형(채널 정치 중립) |
| `news_feeds.py` | RSS/Atom 파싱, URL 정규화(추적 파라미터 제거), 날짜 UTC 변환, 텍스트 NFC |
| `news_cluster.py` | 같은 사건 묶기: 제목 bigram Jaccard ≥ 0.20, 단일 연결, 48시간 창 |
| `news_store.py` | `articles.jsonl` 읽기·원자적 쓰기·URL 중복 제거·보존 정리 |
| `news_collect.py` | 수집 오케스트레이션 + CLI |
| `articles.jsonl` | 수집 결과(런타임 데이터, git 제외) |

## 사용

```bash
python3 news_collect.py run                 # 수집 1회 → {"added", "total", "clusters", "errors"}
python3 news_collect.py list --hours 24     # 최근 기사(발행 시각 역순)
```

## 규칙

- **robots.txt 준수**: 4xx는 허용, 5xx·접속 실패는 불허(RFC 9309). Google News는 `Disallow: /`라서 쓰지 않는다.
- **본문 전문 저장 금지**: RSS 요약문만 `snippet`(최대 500자)으로 남긴다. 슬랙 공유는 제목·링크·자체 요약까지만.
- **포털 스크래핑 금지**: 네이버·다음 페이지는 긁지 않는다(필요하면 공식 검색 API).
- 같은 호스트는 robots 요청 포함 1초 간격. 소스별 실패는 어떤 예외든 격리해서 `errors`에 남기고, 깨진 항목은 그 항목만 건너뛴다.
- 전체 데드라인 90초(cron 120초 안): 넘기면 남은 소스는 건너뛰고 모은 것까지 저장한다. 응답은 5MB 상한.
- 동시 실행은 `.articles.jsonl.lock` flock으로 막는다(잡지 못하면 `{"skipped": ...}`). 저장소의 깨진 줄은 경고 후 건너뛴다.
- 시간대 없는 날짜는 KST로 본다. robots 판정 토큰은 `siasa-news-digest`.
- 갱신 중단 피드(최신 기사가 7일보다 오래됨)는 오류로 보고 기사를 버린다. 1시간 넘게 미래인 발행 시각은 비운다.
- 보존 14일(`fetched_at` 기준). SQLite는 쓰지 않는다.

## 소스 실측 메모 (2026-11-29)

- 한겨레: `pubDate`·`description` 없음 → 날짜는 `fetched_at`, 요약문 없음
- 한국경제: `description` 없음 / 경향: 날짜가 `dc:date`
- 매경: 비표준 `+09:00` 시간대 → 파서가 보정
- 탈락: JTBC(2024-10-29 갱신 중단), 정책브리핑(RSS URL 404), 중앙(`rss.joins.com` 접속 불가)
- 묶음 크기만으로 중요도를 판단하지 않는다: 연합 기상특보처럼 한 언론사의 정형 단신이 묶일 수 있다.
  중요도는 **보도한 언론사 수**로 본다(Phase 2).

## 알려진 한계 (2026-11-29 리뷰, 보류)

- URL 끝 슬래시·http/https 차이는 같은 기사로 합치지 않는다(중복이 남을 수 있음, 다른 기사가 합쳐지는 충돌은 없음).
- 보존은 `fetched_at` 기준이라, 14일 넘게 피드에 남아 있는 항목은 다시 수집될 수 있다.
- robots는 요청 URL에만 적용하고 리다이렉트 목적지는 따로 보지 않는다.
- 단일 연결 묶기는 연쇄 병합이 가능하다(48시간 창으로 완화). 묶기 비용은 O(n²): 3,000건 약 4초, 5,000건을 넘으면 재검토.
