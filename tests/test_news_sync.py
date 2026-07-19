"""news_sync — 클라우드 Firestore(fake) → DuckDB pull. Timestamp→iso 변환·dedup. gcp 불요(fake client)."""
from datetime import datetime, timezone

import pytest

from dbnews.store_duckdb import DuckDBStore
from dbnews.sync.news_sync import sync_collection, sync_news, _watermark


class _Snap:
    def __init__(self, id_, data):
        self.id = id_
        self._d = data
    def to_dict(self):
        return self._d


class _DeadlineExceeded(Exception):
    """무제한 스트림이 Firestore 실행 데드라인(~60초)을 넘겨 끊기는 상황을 모사 — 페이지네이션 강제."""


class _Query:
    def __init__(self, snaps, *, lim=None, after=None):
        self._snaps, self._lim, self._after = snaps, lim, after
    def order_by(self, *_a, **_k):
        return self
    def where(self, *_a, **_k):       # 위치·키워드 both(FieldFilter 폴백 대응)
        return self
    def limit(self, n):
        return _Query(self._snaps, lim=n, after=self._after)
    def start_after(self, snap):      # 커서=문서 스냅샷. id 위치 다음부터.
        return _Query(self._snaps, lim=self._lim, after=snap.id)
    def stream(self):
        data = self._snaps
        if self._after is not None:
            ids = [s.id for s in data]
            data = data[ids.index(self._after) + 1:]
        if self._lim is None:         # 무제한 스트림 = 데드라인 크래시(실측 재현) → 페이징 강제
            raise _DeadlineExceeded("unbounded stream exceeds execution deadline")
        return iter(data[:self._lim])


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


def test_watermark_reads_ts_field_from_json(store):
    # embedded_at은 컬럼이 아니라 data JSON에만 있다 — 워터마크가 JSON에서 읽어야 증분이 전진한다.
    # (컬럼 조회하면 BinderException→None으로 매 실행 전체 pull: 버그 1 회귀 테스트.)
    store.save_docs("item_vectors", [
        {"id": "v1", "vector": [0.1], "embedded_at": "2026-07-19T01:00:00+00:00"},
        {"id": "v2", "vector": [0.2], "embedded_at": "2026-07-19T03:00:00+00:00"}])
    assert _watermark(store, "item_vectors", "embedded_at") == "2026-07-19T03:00:00+00:00"


def test_watermark_none_on_missing_table(store):
    assert _watermark(store, "neverseen", "embedded_at") is None   # 최초 실행(테이블 없음)


def test_sync_collection_paginates_large_result(store):
    # Firestore 단일 쿼리는 실행 데드라인(~60초)이 있어 대량(수만 건)을 한 스트림으로 못 읽는다
    # (실측: ~41k에서 503 EXECUTION_DEADLINE_EXCEEDED). 커서 페이지네이션으로 전량을 읽어야 한다.
    # fake는 무제한 스트림을 데드라인 크래시로 모사하므로, 페이징 안 하면 이 테스트가 터진다(버그 회귀).
    ts = datetime(2026, 7, 19, tzinfo=timezone.utc)          # 전부 동일 타임스탬프 — 커서가 문서로 전진해야
    snaps = [_Snap(f"i{i:04d}", {"title": str(i), "fetched_at": ts}) for i in range(2500)]
    n = sync_collection(store, _FS({"items": snaps}), "items", "news",
                        ts_field="fetched_at", batch=1000)      # 2500 → 3페이지(1000·1000·500)
    assert n == 2500 and store.count("news") == 2500            # 유실·중복 없이 전량


def test_sync_collection_limit_caps_total(store):
    ts = datetime(2026, 7, 19, tzinfo=timezone.utc)
    snaps = [_Snap(f"i{i:04d}", {"title": str(i), "fetched_at": ts}) for i in range(2500)]
    n = sync_collection(store, _FS({"items": snaps}), "items", "news",
                        ts_field="fetched_at", batch=1000, limit=1500)   # 상한 1500
    assert n == 1500 and store.count("news") == 1500
