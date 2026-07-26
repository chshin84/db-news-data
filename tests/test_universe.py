"""PIT 유니버스 도출 — constituent에서 종목 도출 + index_members/index_changes/delisted 적재. HTTP 주입."""
import pytest

from dbnews.collect.universe import (
    collect_universe, collect_universe_screener, INDEX_ENDPOINTS)

FA = "2026-07-13T00:00:00+00:00"
CD = "20260713"          # 캡처일(YYYYMMDD) — 엔트리포인트가 부여하는 문서 id 조각


class _Store:
    def __init__(self):
        self.snaps = {}         # collection -> {id: doc}
        self.docs = {}          # collection -> {id: doc}
    def save_snapshot(self, col, doc_id, data):
        self.snaps.setdefault(col, {})[doc_id] = data
    def save_docs(self, col, docs):
        d = self.docs.setdefault(col, {})
        for x in docs:
            d[x["id"]] = x
        return len(docs)


def _members(*syms):
    return [{"symbol": s, "name": s, "sector": "X"} for s in syms]


def test_index_endpoints_cover_three_indices():
    assert set(INDEX_ENDPOINTS) == {"sp500", "nasdaq", "dowjones"}


def test_collect_universe_unions_and_dedups_symbols():
    store = _Store()
    current = {"sp500": _members("AAPL", "MSFT"), "nasdaq": _members("MSFT", "NVDA")}
    uni = collect_universe(
        store,
        fetch_current=lambda idx: current[idx],
        fetch_changes=lambda idx: [{"dateAdded": "June 29, 2026", "addedSecurity": "X"}],
        fetch_delisted=lambda: [{"symbol": "OLDCO", "delistedDate": "2020-01-01"}],
        indices=["sp500", "nasdaq"], fetched_at=FA)
    assert uni == ["AAPL", "MSFT", "NVDA"]                       # 합집합·중복제거·정렬


def test_collect_universe_stores_pit_collections():
    store = _Store()
    collect_universe(
        store,
        fetch_current=lambda idx: _members("AAPL"),
        fetch_changes=lambda idx: [{"dateAdded": "June 29, 2026", "addedSecurity": "X", "removedTicker": "Y"}],
        fetch_delisted=lambda: [{"symbol": "OLDCO", "companyName": "Old Co", "delistedDate": "2020-01-01"}],
        indices=["sp500"], fetched_at=FA)
    assert store.snaps["index_members"]["sp500"]["members"][0]["symbol"] == "AAPL"
    assert store.snaps["index_changes"]["sp500"]["changes"][0]["removedTicker"] == "Y"
    assert store.docs["delisted"]["OLDCO"]["delistedDate"] == "2020-01-01"   # 심볼별 문서


def test_collect_universe_one_index_failure_does_not_block_others():
    store = _Store()

    def fetch_current(idx):
        if idx == "nasdaq":
            raise RuntimeError("down")
        return _members("AAPL")

    uni = collect_universe(store, fetch_current,
                           fetch_changes=lambda idx: [], fetch_delisted=lambda: [],
                           indices=["nasdaq", "sp500"], fetched_at=FA)
    assert uni == ["AAPL"]                                       # nasdaq 실패해도 sp500 유지


def test_collect_universe_fails_loud_on_unknown_index():
    with pytest.raises(ValueError, match="인덱스"):
        collect_universe(_Store(), lambda idx: [], lambda idx: [], lambda: [],
                         indices=["russell2000"], fetched_at=FA)


def test_collect_universe_screener_sorts_by_mcap_and_caps():
    store = _Store()
    rows = [
        {"symbol": "SMALL", "companyName": "Small", "marketCap": 1_000, "sector": "T"},
        {"symbol": "BIG", "companyName": "Big", "marketCap": 9_000, "sector": "T"},
        {"symbol": "MID", "companyName": "Mid", "marketCap": 5_000, "sector": "T"},
    ]
    uni = collect_universe_screener(store, lambda: rows, limit=2,
                                    capture_date=CD, fetched_at=FA)
    assert uni == ["BIG", "MID"]                              # 시총 상위 2, 티커 정렬 반환
    members = store.snaps["index_members"][f"screener__{CD}"]["members"]
    assert [m["symbol"] for m in members] == ["BIG", "MID"]   # 스냅샷=시총 내림차순 상위 N
    assert store.snaps["index_members"][f"screener__{CD}"]["limit"] == 2


def test_collect_universe_screener_keeps_every_capture_date():
    """캡처일마다 그날 명단이 남아야 한다 — 덮어쓰면 과거 명단은 FMP에서 되받을 수 없다."""
    store = _Store()
    collect_universe_screener(store, lambda: [{"symbol": "OLD", "marketCap": 9}],
                              limit=1000, capture_date="20260713", fetched_at=FA)
    collect_universe_screener(store, lambda: [{"symbol": "NEW", "marketCap": 9}],
                              limit=1000, capture_date="20260714", fetched_at=FA)
    snaps = store.snaps["index_members"]
    assert [m["symbol"] for m in snaps["screener__20260713"]["members"]] == ["OLD"]
    assert [m["symbol"] for m in snaps["screener__20260714"]["members"]] == ["NEW"]


def test_collect_universe_screener_same_capture_date_is_idempotent():
    """같은 날 재실행은 같은 id로 덮어써 행이 늘지 않는다."""
    store = _Store()
    for _ in range(2):
        collect_universe_screener(store, lambda: [{"symbol": "AAPL", "marketCap": 1}],
                                  limit=1000, capture_date=CD, fetched_at=FA)
    assert list(store.snaps["index_members"]) == [f"screener__{CD}"]
    snap = store.snaps["index_members"][f"screener__{CD}"]
    assert snap["index"] == "screener" and snap["capture_date"] == CD
