"""DuckDBStore — write 계약(save_docs·filter_new_ids_in·save_snapshot·bars·price)·멱등·dedup."""
import pytest

from dbnews.store_duckdb import DuckDBStore


@pytest.fixture
def store(tmp_path):
    with DuckDBStore(str(tmp_path / "t.duckdb")) as s:
        yield s


def test_save_docs_and_get_by_symbol(store):
    n = store.save_docs("income", [
        {"id": "AAPL__2025", "symbol": "AAPL", "date": "2025-09-27", "revenue": 100},
        {"id": "MSFT__2025", "symbol": "MSFT", "date": "2025-09-27", "revenue": 50}])
    assert n == 2
    aapl = store.get_docs("income", symbol="AAPL")
    assert len(aapl) == 1 and aapl[0]["revenue"] == 100 and aapl[0]["symbol"] == "AAPL"


def test_filter_new_ids_in_dedup_preserves_order(store):
    store.save_docs("income", [{"id": "A__1", "symbol": "A"}])
    new = store.filter_new_ids_in("income", ["A__1", "A__2", "A__3"])
    assert new == ["A__2", "A__3"]                 # 이미 있는 A__1 제외, 입력 순서 보존


def test_filter_new_ids_in_empty_table(store):
    assert store.filter_new_ids_in("neverseen", ["X__1", "X__2"]) == ["X__1", "X__2"]


def test_insert_or_replace_idempotent(store):
    store.save_docs("income", [{"id": "A__1", "symbol": "A", "revenue": 1}])
    store.save_docs("income", [{"id": "A__1", "symbol": "A", "revenue": 2}])   # 같은 id 덮어씀
    assert store.count("income") == 1
    assert store.get_snapshot("income", "A__1")["revenue"] == 2


def test_snapshot_and_price(store):
    store.save_snapshot("profiles", "AAPL", {"symbol": "AAPL", "data": [{"sector": "Tech"}]})
    assert store.get_snapshot("profiles", "AAPL")["data"][0]["sector"] == "Tech"
    store.save_price("SPX", {"symbol": "SPX", "close": 5000})
    assert store.get_price("SPX")["close"] == 5000


def test_bars_dedup_and_ordered(store):
    # 실제 바는 symbol(^GSPC) ≠ key(sp500) — get_bars는 내부 key로 조회해야 한다(버그 2 회귀).
    store.save_bars([{"id": "SPX__20260719", "key": "sp500", "symbol": "^GSPC",
                      "datetime": "2026-07-19", "close": 5000}])
    new = store.filter_new_bar_ids(["SPX__20260719", "SPX__20260720"])
    assert new == ["SPX__20260720"]                # 새 바만
    bars = store.get_bars("sp500")                  # key로 조회(symbol=^GSPC와 다름)
    assert len(bars) == 1 and bars[0]["close"] == 5000


def test_bad_collection_name_fails_loud(store):
    with pytest.raises(ValueError, match="컬렉션명"):
        store.save_docs("bad; DROP", [{"id": "x"}])
