"""news_sync — 클라우드 Firestore(fake) → DuckDB pull. Timestamp→iso 변환·dedup. gcp 불요(fake client)."""
from datetime import datetime, timezone

import pytest

from dbnews.store_duckdb import DuckDBStore
from dbnews.sync.news_sync import sync_collection, sync_news


class _Snap:
    def __init__(self, id_, data):
        self.id = id_
        self._d = data
    def to_dict(self):
        return self._d


class _Query:
    def __init__(self, snaps):
        self._snaps = snaps
    def order_by(self, *_a, **_k):
        return self
    def where(self, *_a, **_k):       # 위치·키워드 both(FieldFilter 폴백 대응)
        return self
    def limit(self, *_a, **_k):
        return self
    def stream(self):
        return iter(self._snaps)


class _Coll:
    def __init__(self, snaps):
        self._snaps = snaps
    def order_by(self, *_a, **_k):
        return _Query(self._snaps)
    def where(self, *_a, **_k):
        return _Query(self._snaps)


class _FS:
    def __init__(self, mapping):
        self._m = mapping
    def collection(self, name):
        return _Coll(self._m.get(name, []))


@pytest.fixture
def store(tmp_path):
    with DuckDBStore(str(tmp_path / "t.duckdb")) as s:
        yield s


def test_sync_collection_pulls_and_isoifies_timestamps(store):
    ts = datetime(2026, 7, 19, 3, 0, tzinfo=timezone.utc)
    fs = _FS({"items": [_Snap("i1", {"title": "A", "fetched_at": ts})]})
    n = sync_collection(store, fs, "items", "news", ts_field="fetched_at")
    assert n == 1
    doc = store.get_docs("news")[0]
    assert doc["title"] == "A" and doc["id"] == "i1"
    assert doc["fetched_at"].startswith("2026-07-19")     # Timestamp → iso 문자열


def test_sync_collection_dedup_on_rerun(store):
    fs = _FS({"items": [_Snap("i1", {"title": "A", "fetched_at":
                                     datetime(2026, 7, 19, tzinfo=timezone.utc)})]})
    sync_collection(store, fs, "items", "news", ts_field="fetched_at")
    sync_collection(store, fs, "items", "news", ts_field="fetched_at")   # 재실행(같은 id)
    assert store.count("news") == 1                       # INSERT OR REPLACE — 중복 없음


def test_sync_news_pulls_both_collections(store):
    fs = _FS({
        "items": [_Snap("i1", {"title": "A", "fetched_at": datetime(2026, 7, 19, tzinfo=timezone.utc)})],
        "item_vectors": [_Snap("i1", {"vector": [0.1, 0.2], "embedded_at":
                                      datetime(2026, 7, 19, tzinfo=timezone.utc)})],
    })
    counts = sync_news(store, fs)
    assert counts == {"news": 1, "item_vectors": 1}
