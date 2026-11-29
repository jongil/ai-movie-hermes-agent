#!/usr/bin/env bash
# 시사 뉴스 다이제스트 (cron news-digest, deliver=local). 게시는 news_digest.py가 hermes send로 직접 한다.
cd /opt/data/db/news && exec python3 news_digest.py run "$@"
