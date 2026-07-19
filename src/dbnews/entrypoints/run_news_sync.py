"""클라우드 Firestore 뉴스·벡터 → DuckDB pull 엔트리포인트.

인증 두 경로:
  - ADC(홈 PC 영구용, 권장): `gcloud auth application-default login`. 아무 것도 안 주면 이걸 쓴다.
  - 액세스 토큰(FIRESTORE_ACCESS_TOKEN env): 이미 로그인된 gcloud에서 뽑은 단명 토큰. 인터랙티브 로그인
    없이 한 번 돌릴 때(테스트·CI). `gcloud auth print-access-token`으로 얻는다.
읽기 전용(클라우드는 안 건드림). 증분(워터마크)이라 매번 전체 버퍼를 재조회하지 않는다.
DBNEWS_SYNC_LIMIT env로 pull 상한(테스트용, 0=무제한)을 둘 수 있다.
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
    project = os.environ.get("GOOGLE_CLOUD_PROJECT")
    token = os.environ.get("FIRESTORE_ACCESS_TOKEN")
    if token:                              # 단명 토큰 경로(인터랙티브 로그인 불요)
        from google.oauth2.credentials import Credentials
        fs = firestore.Client(project=project, credentials=Credentials(token=token))
    else:                                  # ADC 경로(홈 PC 영구)
        fs = firestore.Client(project=project)
    limit = int(os.environ.get("DBNEWS_SYNC_LIMIT", "0")) or None
    with make_store() as store:
        counts = sync_news(store, fs, limit=limit)
    log.info("news sync done: %s (limit=%s)", counts, limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
