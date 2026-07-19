"""섹터·산업 P/E 수집 → DuckDB(로컬). FMP sector-pe-snapshot / industry-pe-snapshot.

시장 전체(종목 무관) 데이터라 콜이 몇 개뿐이다 — snapshot 한 콜에 그 날짜·거래소의 전 섹터/산업이 온다.
최근 며칠(자가치유)을 거래소별로 스냅샷해 dedup 적재한다(하루 ~12콜: 3일 × 2거래소 × 섹터·산업).
후행 P/E다. 비밀(FMP_API_KEY)은 헤더로만 실어 URL·로그에 안 남긴다.
"""
from __future__ import annotations
import logging
import os
from datetime import datetime, timedelta, timezone

import httpx

from ..collect.market_pe import collect_pe
from ..factory import make_store

log = logging.getLogger("dbnews.run_market_pe")
BASE_FMP = "https://financialmodelingprep.com/stable/"
EXCHANGES = ["NASDAQ", "NYSE"]        # 미국 주요 거래소 — P/E는 거래소별로 나온다
LOOKBACK_DAYS = 3                     # 최근 며칠 스냅샷(놓친 날 자가치유, dedup이 중복 제거)


def main(argv=None) -> int:
    logging.basicConfig(level=os.environ.get("DBNEWS_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    api_key = os.environ["FMP_API_KEY"]              # fail-loud
    fetched_at = datetime.now(timezone.utc).isoformat()
    today = datetime.now(timezone.utc).date()
    dates = [(today - timedelta(days=i)).isoformat() for i in range(LOOKBACK_DAYS)]
    fmp = httpx.Client(timeout=30.0, headers={"apikey": api_key})

    def _get(path: str, params: dict):
        r = fmp.get(f"{BASE_FMP}{path}", params=params)
        r.raise_for_status()
        return r.json()

    def _snapshot(endpoint):
        """endpoint(sector-pe-snapshot|industry-pe-snapshot)를 거래소별 fetch로. 각 거래소는
        최근 며칠 스냅샷을 이어붙여 반환(collect_pe가 dedup)."""
        def fetch(exch):
            rows = []
            for d in dates:
                rows += _get(endpoint, {"date": d, "exchange": exch}) or []
            return rows
        return fetch

    try:
        with make_store() as store:
            n_sec = collect_pe(store, _snapshot("sector-pe-snapshot"),
                               table="sector_pe", key_field="sector",
                               exchanges=EXCHANGES, fetched_at=fetched_at)
            n_ind = collect_pe(store, _snapshot("industry-pe-snapshot"),
                               table="industry_pe", key_field="industry",
                               exchanges=EXCHANGES, fetched_at=fetched_at)
            log.info("market_pe done: sector_pe +%d, industry_pe +%d (dates=%s)", n_sec, n_ind, dates)
    finally:
        fmp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
