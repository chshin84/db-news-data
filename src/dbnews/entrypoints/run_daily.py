"""홈 PC 1일 1회 오케스트레이션 — 아래 STEPS에 선언된 단계를 순서대로 실행한다(단계 목록의 SSOT는 STEPS).

한 단계가 실패해도 나머지는 진행한다(격리 — 뉴스 pull이 죽어도 FMP는 받는다). 하나라도 실패면 exit 1
(홈 PC 스케줄러가 알아채게). 홈 PC의 작업 스케줄러가 이걸 1일 1회 호출하는 것을 전제한다.
"""
from __future__ import annotations
import logging
import os
from datetime import date

from . import run_news_sync, run_factors, run_prices, run_market_pe

log = logging.getLogger("dbnews.run_daily")

# 무거운 주간 패스를 도는 요일(월=0 … 토=5). 토요일에 두는 이유는 금요일 종가까지 반영된 상태이고
# 평일 아침 실행과 겹치지 않기 때문이다. 이날 하루만 전 스펙(약 14,000콜, 20분대)을 받는다.
WEEKLY_PASS_WEEKDAY = 5


def cadence_for(day: date) -> str:
    """그날 팩터 수집을 어느 cadence로 돌릴지 — 주간 패스 요일이면 전량, 아니면 daily만.

    daily에는 백필 불가(estimates·price_targets·profiles)와 당일 값이 필요한 것(prices_eod)만 있어
    평일은 4,000콜 안쪽으로 끝난다. 나머지는 부르면 과거가 통째로 오므로 주 1회로 잃는 것이 없다.
    주간 패스가 실패하면 그 주치를 놓치는데, 단계 실패는 종료 코드로 드러나므로 다시 돌리면 된다."""
    return "all" if day.weekday() == WEEKLY_PASS_WEEKDAY else "daily"


def _factors(argv):
    """팩터 단계 — 요일에 따라 cadence를 골라 run_factors에 넘긴다."""
    cadence = cadence_for(date.today())
    log.info("factors cadence=%s (주간 패스 요일=%d)", cadence, WEEKLY_PASS_WEEKDAY)
    return run_factors.main(["--cadence", cadence])


# 단계 목록 SSOT — 순서대로 실행한다. 다른 문서에 이 목록을 복제하지 말고 여기를 가리켜라.
STEPS = [("news_sync", run_news_sync.main),
         ("factors", _factors),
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
