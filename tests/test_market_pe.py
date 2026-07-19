"""섹터·산업 P/E 수집 — 키·거래소·날짜로 저장, pe=0/누락 드롭, dedup, 거래소 루프, fail-soft. HTTP 주입."""
from dbnews.collect.market_pe import collect_pe

FA = "2026-07-17T00:00:00+00:00"


class _Store:
    def __init__(self):
        self.docs = {}
    def filter_new_ids_in(self, col, ids):
        have = self.docs.get(col, {})
        return [i for i in ids if i not in have]
    def save_docs(self, col, docs):
        d = self.docs.setdefault(col, {})
        for x in docs:
            d[x["id"]] = x
        return len(docs)


def _fetch(mapping):
    def f(exch):
        return mapping.get(exch, [])
    return f


def test_collect_pe_stores_by_key_exchange_date():
    store = _Store()
    fetch = _fetch({"NASDAQ": [
        {"date": "2026-07-17", "sector": "Technology", "exchange": "NASDAQ", "pe": 30.5},
        {"date": "2026-07-17", "sector": "Energy", "exchange": "NASDAQ", "pe": 17.2}]})
    n = collect_pe(store, fetch, table="sector_pe", key_field="sector",
                   exchanges=["NASDAQ"], fetched_at=FA)
    assert n == 2
    d = store.docs["sector_pe"]["Technology__NASDAQ__20260717"]
    assert d["pe"] == 30.5 and d["symbol"] == "Technology" and d["source"] == "fmp"


def test_collect_pe_drops_zero_and_missing():
    store = _Store()
    fetch = _fetch({"NASDAQ": [
        {"date": "2026-07-17", "sector": "Tech", "exchange": "NASDAQ", "pe": 20},
        {"date": "2026-07-17", "sector": "NoData", "exchange": "NASDAQ", "pe": 0},   # 데이터 없음
        {"sector": "NoDate", "exchange": "NASDAQ", "pe": 15},                        # 날짜 없음
        {"date": "2026-07-17", "exchange": "NASDAQ", "pe": 15}]})                    # 섹터 없음
    n = collect_pe(store, fetch, table="sector_pe", key_field="sector",
                   exchanges=["NASDAQ"], fetched_at=FA)
    assert n == 1 and list(store.docs["sector_pe"]) == ["Tech__NASDAQ__20260717"]


def test_collect_pe_dedups_on_rerun():
    store = _Store()
    fetch = _fetch({"NASDAQ": [{"date": "2026-07-17", "sector": "Tech", "exchange": "NASDAQ", "pe": 20}]})
    collect_pe(store, fetch, table="sector_pe", key_field="sector", exchanges=["NASDAQ"], fetched_at=FA)
    n2 = collect_pe(store, fetch, table="sector_pe", key_field="sector", exchanges=["NASDAQ"], fetched_at=FA)
    assert n2 == 0                                    # 같은 (섹터,거래소,날짜) 재적재 안 함


def test_collect_pe_loops_exchanges_and_works_for_industry():
    store = _Store()
    fetch = _fetch({
        "NASDAQ": [{"date": "2026-07-17", "industry": "Semiconductors", "exchange": "NASDAQ", "pe": 40}],
        "NYSE": [{"date": "2026-07-17", "industry": "Banks", "exchange": "NYSE", "pe": 12}]})
    n = collect_pe(store, fetch, table="industry_pe", key_field="industry",
                   exchanges=["NASDAQ", "NYSE"], fetched_at=FA)
    assert n == 2
    assert set(store.docs["industry_pe"]) == {"Semiconductors__NASDAQ__20260717", "Banks__NYSE__20260717"}


def test_collect_pe_one_exchange_failure_does_not_block_others():
    store = _Store()

    def fetch(exch):
        if exch == "NASDAQ":
            raise RuntimeError("down")
        return [{"date": "2026-07-17", "sector": "Tech", "exchange": "NYSE", "pe": 20}]

    n = collect_pe(store, fetch, table="sector_pe", key_field="sector",
                   exchanges=["NASDAQ", "NYSE"], fetched_at=FA)
    assert n == 1                                     # NASDAQ 실패해도 NYSE는 적재
