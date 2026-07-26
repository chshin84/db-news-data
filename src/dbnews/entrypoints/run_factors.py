"""FMP 팩터·펀더멘털 수집 → DuckDB(로컬). newsstore run_factors의 로컬 판.

수집 로직(collect/factors·universe)은 그대로 재사용하고 스토어만 DuckDB로 바꾼다.
**로컬이라 dedup-read가 무료**(Firestore read 비용 폭탄이 없음) → cadence 분리가 불필요하니 기본 all로
전체를 수집한다. 비밀(FMP_API_KEY)은 헤더로만 실어 URL·로그에 안 남긴다.
"""
from __future__ import annotations
import argparse
import logging
import os
from datetime import datetime, timedelta, timezone

import httpx
import yaml

from ..collect.factors import specs_for, run_factor_pass
from ..collect.universe import collect_universe, collect_universe_screener, INDEX_ENDPOINTS
from ..factory import make_store

log = logging.getLogger("dbnews.run_factors")
BASE_FMP = "https://financialmodelingprep.com/stable/"


def _require(raw: dict, path: str, key: str):
    """필수 키를 꺼낸다 — 없으면 어떤 키가 빠졌는지 알려주고 중단한다.

    코드 쪽 기본값을 두지 않는 이유는 값의 집을 config 한 곳으로 모으기 위해서다(SSOT). 특히
    universe에 기본값이 있으면 키 누락이나 오타가 조용히 다른 유니버스로 넘어가 수집 대상 자체가
    바뀐다(screener 1,000종목 ↔ constituent ~600종목)."""
    if key not in raw:
        raise ValueError(f"{path}: '{key}' 키가 필요하다 — config에 명시하라(코드 기본값 없음)")
    return raw[key]


def load_factors_config(path: str) -> dict:
    """config/factors.yaml → {universe, indices, screener_limit, max_symbols}. fail-loud."""
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    universe = _require(raw, path, "universe")
    if universe not in ("screener", "constituent"):
        raise ValueError(f"{path}: universe는 screener|constituent — {universe!r}")
    indices = raw.get("indices") or []
    if universe == "constituent":
        if not isinstance(indices, list) or not indices:
            raise ValueError(f"{path}: universe=constituent는 'indices' 리스트가 필요하다")
        for idx in indices:
            if idx not in INDEX_ENDPOINTS:
                raise ValueError(f"{path}: 모르는 인덱스 {idx!r} — {sorted(INDEX_ENDPOINTS)} 중 하나")
    screener_limit = _require(raw, path, "screener_limit")
    if not isinstance(screener_limit, int) or screener_limit <= 0:
        raise ValueError(f"{path}: screener_limit는 양의 정수여야 한다 — {screener_limit!r}")
    max_symbols = _require(raw, path, "max_symbols")
    if not isinstance(max_symbols, int) or max_symbols < 0:
        raise ValueError(f"{path}: max_symbols는 0 이상 정수여야 한다 — {max_symbols!r}")
    return {"universe": universe, "indices": indices,
            "screener_limit": screener_limit, "max_symbols": max_symbols}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="dbnews FMP factor collector → DuckDB")
    ap.add_argument("--config", default="config/factors.yaml")
    ap.add_argument("--cadence", default="all", choices=["daily", "weekly", "all"])
    args = ap.parse_args(argv)
    logging.basicConfig(level=os.environ.get("DBNEWS_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    api_key = os.environ["FMP_API_KEY"]              # fail-loud: 없으면 KeyError로 즉시 중단
    cfg = load_factors_config(args.config)
    specs = specs_for(args.cadence)

    now = datetime.now(timezone.utc)
    fetched_at = now.isoformat()
    capture_date = now.strftime("%Y%m%d")            # §2 as-of 문서 id 조각
    fmp = httpx.Client(timeout=30.0, headers={"apikey": api_key})
    # 동시+분당 윈도우 페이싱 — FMP 750콜/분 아래 안전방으로 분당 600(기본). httpx.Client는 스레드 안전.
    per_min = float(os.environ.get("DBNEWS_FACTOR_PER_MIN", "600"))
    workers = int(os.environ.get("DBNEWS_FACTOR_WORKERS", "8"))

    def _get(path: str, params: dict):
        r = fmp.get(f"{BASE_FMP}{path}", params=params)
        r.raise_for_status()
        return r.json()

    def fetch_current(idx):  return _get(INDEX_ENDPOINTS[idx][0], {})
    def fetch_changes(idx):  return _get(INDEX_ENDPOINTS[idx][1], {})
    def fetch_delisted():    return _get("delisted-companies", {})
    def fetch_screener():
        return _get("company-screener", {"exchange": "NASDAQ,NYSE", "isEtf": "false",
                    "isFund": "false", "isActivelyTrading": "true", "limit": cfg["screener_limit"]})

    def fetch_spec(spec, symbol):
        params = {"symbol": symbol, **spec.params}
        if spec.lookback_days:          # limit이 안 먹고 날짜 범위로만 창이 열리는 엔드포인트
            params["from"] = (now - timedelta(days=spec.lookback_days)).date().isoformat()
            params["to"] = now.date().isoformat()
        return _get(spec.endpoint, params)

    try:
        with make_store() as store:
            if cfg["universe"] == "screener":
                universe = collect_universe_screener(store, fetch_screener,
                                                     limit=cfg["screener_limit"],
                                                     capture_date=capture_date, fetched_at=fetched_at)
            else:
                universe = collect_universe(store, fetch_current, fetch_changes, fetch_delisted,
                                            cfg["indices"], fetched_at=fetched_at)
            if cfg["max_symbols"]:
                universe = universe[:cfg["max_symbols"]]
            counts = run_factor_pass(store, fetch_spec, universe, specs, capture_date=capture_date,
                                     fetched_at=fetched_at, per_minute=per_min, max_workers=workers)
            log.info("factor collect done (cadence=%s): %d doc(s) over %d symbols; %s",
                     args.cadence, sum(counts.values()), len(universe), counts)
    finally:
        fmp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
