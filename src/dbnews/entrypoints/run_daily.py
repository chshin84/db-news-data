"""홈 PC 1일 1회 오케스트레이션 — 아래 STEPS에 선언된 단계를 순서대로 실행한다(단계 목록의 SSOT는 STEPS).

한 단계가 실패해도 나머지는 진행한다(격리 — 뉴스 pull이 죽어도 FMP는 받는다). 하나라도 실패면 exit 1
(홈 PC 스케줄러가 알아채게). 홈 PC의 작업 스케줄러가 이걸 1일 1회 호출하는 것을 전제한다.
"""
from __future__ import annotations
import logging
import os

from . import run_news_sync, run_factors, run_prices, run_market_pe

log = logging.getLogger("dbnews.run_daily")

# 단계 목록 SSOT — 순서대로 실행한다. 다른 문서에 이 목록을 복제하지 말고 여기를 가리켜라.
STEPS = [("news_sync", run_news_sync.main),
         ("factors", run_factors.main),
         ("prices", run_prices.main),
         ("market_pe", run_market_pe.main)]


def main(argv=None) -> int:
    logging.basicConfig(level=os.environ.get("DBNEWS_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx는 요청마다 INFO 한 줄을 남겨 하루 로그의 절반이 HTTP 잡음이 된다(실측 20,190줄 중 10,037줄).
    # 정작 봐야 할 단계별 요약이 묻히므로 경고 이상만 남긴다. dbnews 자체 로거는 그대로 둔다.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    rc = 0
    for name, fn in STEPS:
        log.info("=== %s 시작 ===", name)
        try:
            r = fn([])
            if r:
                rc = r
                log.error("%s exit %d", name, r)
        except Exception:
            log.exception("%s 실패(다른 단계는 계속)", name)
            rc = 1
    log.info("=== run_daily 종료 rc=%d ===", rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
