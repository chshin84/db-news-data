"""클라우드 Firestore 뉴스·벡터 → DuckDB pull 엔트리포인트.

인증: ADC(권장 — `gcloud auth application-default login`) 또는 서비스계정 키(GOOGLE_APPLICATION_CREDENTIALS).
읽기 전용(클라우드는 안 건드림). 증분(워터마크)이라 매번 전체 버퍼를 재조회하지 않는다(sync/news_sync).
"""
from __future__ import annotations
import logging
import os

from ..factory import make_store
from ..sync.news_sync import sync_news

log = logging.getLogger("dbnews.run_news_sync")


def main(argv=None) -> int:
    logging.basicConfig(level=os.environ.get("DBNEWS_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from google.cloud import firestore     # lazy — [gcp] extra 설치 환경에서만
    fs = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT"))
    with make_store() as store:
        counts = sync_news(store, fs)
    log.info("news sync done: %s", counts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
