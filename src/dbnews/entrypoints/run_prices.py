"""FMP + Yahoo 하이브리드 가격 수집(5분봉) → DuckDB(로컬). newsstore run_prices의 로컬 판.

수집 로직(collect/prices)은 그대로 재사용하고 스토어만 DuckDB로. FMP stable REST(헤더 apikey),
Premium 미커버 종목만 Yahoo 5m 폴백(명단은 config/prices.yaml의 source 필드), 미국채는 treasury-rates
일봉. 심볼 SSOT=config/prices.yaml.
"""
from __future__ import annotations
import argparse
import logging
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from ..collect.prices import load_price_symbols, run_price_pass
from ..factory import make_store

log = logging.getLogger("dbnews.run_prices")
BASE_FMP = "https://financialmodelingprep.com/stable/"
BASE_YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
INTRADAY_LOOKBACK_DAYS = 3
YAHOO_INTRADAY_RANGE = "5d"
TREASURY_LOOKBACK_DAYS = 60


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="dbnews price collector (FMP + Yahoo, 5min) → DuckDB")
    ap.add_argument("--symbols", default="config/prices.yaml")
    args = ap.parse_args(argv)
    logging.basicConfig(level=os.environ.get("DBNEWS_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    api_key = os.environ["FMP_API_KEY"]              # fail-loud
    symbols = load_price_symbols(args.symbols)
    fmp = httpx.Client(timeout=30.0, headers={"apikey": api_key})
    yahoo = httpx.Client(timeout=15.0, headers={"User-Agent": UA})

    def fmp_intraday(symbol: str) -> list:
        today = datetime.now(timezone.utc).date()
        frm = today - timedelta(days=INTRADAY_LOOKBACK_DAYS)
        r = fmp.get(f"{BASE_FMP}historical-chart/5min",
                    params={"symbol": symbol, "from": frm.isoformat(), "to": today.isoformat()})
        r.raise_for_status()
        return r.json()

    def fmp_treasury() -> list:
        today = datetime.now(timezone.utc).date()
        frm = today - timedelta(days=TREASURY_LOOKBACK_DAYS)
        r = fmp.get(f"{BASE_FMP}treasury-rates",
                    params={"from": frm.isoformat(), "to": today.isoformat()})
        r.raise_for_status()
        return r.json()

    def yahoo_intraday(symbol: str) -> dict:
        r = yahoo.get(f"{BASE_YAHOO}{quote(symbol)}",
                      params={"range": YAHOO_INTRADAY_RANGE, "interval": "5m"})
        r.raise_for_status()
        return r.json()

    fetchers = {"fmp_intraday": fmp_intraday,
                "fmp_treasury": fmp_treasury, "yahoo_intraday": yahoo_intraday}
    delay_s = float(os.environ.get("DBNEWS_PRICE_DELAY_S", "0.0"))
    try:
        with make_store() as store:
            n = run_price_pass(store, fetchers, symbols, delay_s=delay_s)
            log.info("price collect done: %d new bar(s) across %d symbols", n, len(symbols))
    finally:
        fmp.close()
        yahoo.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
