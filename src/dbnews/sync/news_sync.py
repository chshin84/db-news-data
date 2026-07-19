"""클라우드 Firestore 뉴스·벡터 → DuckDB pull(증분). 홈 DB가 클라우드 60일 버퍼를 영구로 흡수한다.

증분: DuckDB에 이미 있는 최신 `fetched_at`(워터마크) 이후 것만 클라우드에서 읽는다 — 매번 전체 버퍼를
재조회하면 Firestore read 비용이 나므로 워터마크로 최소화한다(Firestore 단일필드 인덱스는 자동이라
fetched_at order_by에 별도 인덱스 불요). id로 dedup(INSERT OR REPLACE)이라 재실행 안전.

HTTP(Firestore client)는 주입 — 테스트는 fake, 운영은 google.cloud.firestore.Client(ADC).
"""
from __future__ import annotations
import logging
from datetime import datetime

log = logging.getLogger("dbnews.news_sync")


def _isoify(d: dict) -> dict:
    """Firestore Timestamp·datetime → iso 문자열(DuckDB 저장·워터마크 비교 일관)."""
    out = {}
    for k, v in d.items():
        out[k] = v.isoformat() if hasattr(v, "isoformat") else v
    return out


def _watermark(store, table: str, field: str = "fetched_at"):
    """DuckDB의 최신 <field>(iso 문자열) — **data JSON에서** 뽑는다(컬럼 여부 무관: fetched_at·embedded_at
    둘 다 동작). 스키마엔 fetched_at만 컬럼이라 컬럼 조회하면 embedded_at이 BinderException으로 조용히
    None이 돼 증분이 무너진다(버그 회귀). iso 문자열 max = 시간순이라 정확. 테이블 없으면(최초) None."""
    try:
        r = store.con.execute(
            f"SELECT max(json_extract_string(data, '$.{field}')) FROM \"{table}\"").fetchone()
        return r[0] if r and r[0] else None
    except Exception:
        return None            # 테이블 미존재(최초 실행)


def sync_collection(store, fs_client, fs_coll: str, local_coll: str,
                    *, ts_field: str = "fetched_at", batch: int = 2000,
                    limit: int | None = None) -> int:
    """fs_coll(클라우드) → local_coll(DuckDB). 워터마크 이후만. limit=pull 상한(테스트용). 반환=적재 수."""
    wm = _watermark(store, local_coll, ts_field)
    col = fs_client.collection(fs_coll)
    if wm is not None:
        wm_dt = datetime.fromisoformat(wm)
        # >= (not >): limit 경계가 동일 타임스탬프 그룹에 떨어져도 형제 문서를 영구 유실하지 않는다.
        # 경계 문서 재적재는 id dedup(INSERT OR REPLACE)이라 무해.
        try:                                    # 신 API(FieldFilter) 우선 — 없으면(테스트 등) 위치 인자 폴백
            from google.cloud.firestore_v1.base_query import FieldFilter
            q = col.where(filter=FieldFilter(ts_field, ">=", wm_dt)).order_by(ts_field)
        except ImportError:
            q = col.where(ts_field, ">=", wm_dt).order_by(ts_field)
    else:
        q = col.order_by(ts_field)
    if limit:
        q = q.limit(limit)
    n, docs = 0, []
    for snap in q.stream():
        d = _isoify(snap.to_dict() or {})
        d["id"] = snap.id
        docs.append(d)
        if len(docs) >= batch:
            n += store.save_docs(local_coll, docs)
            docs = []
    if docs:
        n += store.save_docs(local_coll, docs)
    log.info("news_sync %s → %s: %d doc(s) (watermark=%s)", fs_coll, local_coll, n, wm)
    return n


def sync_news(store, fs_client, *, limit: int | None = None) -> dict:
    """뉴스(items) + 임베딩 벡터(item_vectors)를 DuckDB로 pull. 반환={컬렉션: 수}."""
    return {
        "news": sync_collection(store, fs_client, "items", "news",
                                ts_field="fetched_at", limit=limit),
        "item_vectors": sync_collection(store, fs_client, "item_vectors", "item_vectors",
                                        ts_field="embedded_at", limit=limit),
    }
