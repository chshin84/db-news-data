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


def test_intra_batch_duplicate_id_keeps_first_and_returns_input_count(store):
    """한 번의 호출 안에 같은 id가 두 번이면 먼저 온 행이 남고, 반환값은 입력 문서 수다.
    배치 간 덮어쓰기(test_insert_or_replace_idempotent)와 규칙이 다르다 — 호출자가 알아야 할 계약."""
    n = store.save_docs("income", [{"id": "A__1", "symbol": "A", "revenue": 1},
                                   {"id": "A__1", "symbol": "A", "revenue": 2}])
    assert n == 2                                   # 반환값 = 입력 수(실제 적재 행수가 아니다)
    assert store.count("income") == 1
    assert store.get_snapshot("income", "A__1")["revenue"] == 1     # 먼저 온 행이 이긴다


def test_save_docs_survives_non_string_key_fields(store):
    """id·symbol·ts·fetched_at에 문자열이 아닌 값이 와도 배치가 죽지 않는다.

    Arrow 벌크 경로는 이 넷을 문자열 컬럼에 그대로 실으므로, 캐스팅이 없으면 이상 타입 한 건이
    ArrowTypeError로 같은 배치의 정상 문서까지 전부 유실시킨다(news_sync는 클라우드 문서를 필드 검증
    없이 넘긴다). 원본 값은 data JSON에 비파괴로 남아야 한다."""
    n = store.save_docs("news", [
        {"id": "ok1", "symbol": "AAPL", "date": "2026-07-20", "title": "정상"},
        {"id": 12345, "symbol": ["LIST"], "date": 1767225600, "fetched_at": 42, "title": "이상"}])
    assert n == 2
    assert store.count("news") == 2                 # 정상 문서가 함께 유실되지 않는다
    odd = store.get_snapshot("news", "12345")
    assert odd["symbol"] == ["LIST"] and odd["date"] == 1767225600   # 원본 타입은 JSON에 보존
