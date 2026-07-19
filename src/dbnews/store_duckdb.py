"""DuckDB 로컬 스토어 — 뉴스·FMP 팩터·가격을 집 DB(영구)에 적재. newsstore FirestoreStore의 로컬 대체.

컬렉션=테이블, 문서=행. 스키마: id(PK)·symbol·ts·fetched_at·data(JSON 전체 보존). FMP/뉴스 스키마를
JSON으로 그대로 담아 비파괴 보존한다(다운스트림이 json_extract로 뽑는다). **TTL 없음 — 집 DB는 영구.**

수집기(collect/*)가 부르는 write 계약을 구현: save_docs·filter_new_ids_in·save_snapshot·save_bars·
filter_new_bar_ids·save_price. 단일 writer(홈 PC 1일 1회 배치)라 트랜잭션 경합이 없다. 로컬이라
dedup-read도 무료 — 클라우드 Firestore의 read 비용 폭탄(전체 이력 재조회)이 여기선 사라진다.
"""
from __future__ import annotations
import json

import duckdb

_COLS = "(id VARCHAR PRIMARY KEY, symbol VARCHAR, ts VARCHAR, fetched_at VARCHAR, data JSON)"


def _ident(name: str) -> str:
    """테이블명 검증 — 컬렉션명은 코드 상수(SPECS 등)지만 방어적으로 화이트리스트(SQL 인젝션 차단)."""
    if not name or not name.replace("_", "").isalnum():
        raise ValueError(f"부적절한 컬렉션명: {name!r}")
    return name


class DuckDBStore:
    """홈 DB 스토어. path=DuckDB 파일. with 블록으로 열고 닫는다(단일 writer)."""

    def __init__(self, path: str):
        self.con = duckdb.connect(path)
        self._tables: set[str] = set()

    def _ensure(self, table: str) -> str:
        t = _ident(table)
        if t not in self._tables:
            self.con.execute(f'CREATE TABLE IF NOT EXISTS "{t}" {_COLS}')
            self._tables.add(t)
        return t

    @staticmethod
    def _row(d: dict) -> list:
        payload = {k: v for k, v in d.items() if k != "id"}
        return [d["id"], d.get("symbol") or d.get("key"),
                d.get("date") or d.get("datetime") or d.get("as_of"),
                d.get("fetched_at"),
                json.dumps(payload, default=str, ensure_ascii=False)]

    # ── write 계약(수집기가 호출) — INSERT OR REPLACE라 멱등(같은 id 덮어씀) ──
    def save_docs(self, collection: str, docs: list[dict]) -> int:
        if not docs:
            return 0
        t = self._ensure(collection)
        self.con.executemany(f'INSERT OR REPLACE INTO "{t}" VALUES (?,?,?,?,?)',
                             [self._row(d) for d in docs])
        return len(docs)

    def filter_new_ids_in(self, collection: str, ids: list[str]) -> list[str]:
        """collection에 아직 없는 id만(입력 순서 보존). 로컬 read라 전체 조회도 무료."""
        if not ids:
            return []
        t = self._ensure(collection)
        rows = self.con.execute(
            f'SELECT id FROM "{t}" WHERE list_contains(?, id)', [list(ids)]).fetchall()
        existing = {r[0] for r in rows}
        return [i for i in ids if i not in existing]

    def save_snapshot(self, collection: str, doc_id: str, data: dict) -> None:
        self.save_docs(collection, [{"id": doc_id, **data}])

    def save_price(self, key: str, data: dict) -> None:
        self.save_snapshot("prices", key, data)

    def save_bars(self, bars: list[dict]) -> int:
        return self.save_docs("price_bars", bars)

    def filter_new_bar_ids(self, ids: list[str]) -> list[str]:
        return self.filter_new_ids_in("price_bars", ids)

    # ── read(소비자·테스트) ──
    def get_snapshot(self, collection: str, doc_id: str) -> dict:
        t = self._ensure(collection)
        r = self.con.execute(f'SELECT data FROM "{t}" WHERE id=?', [doc_id]).fetchone()
        return {"id": doc_id, **json.loads(r[0])} if r else {}

    def get_price(self, key: str) -> dict:
        return self.get_snapshot("prices", key)

    def get_docs(self, collection: str, *, symbol: str | None = None) -> list[dict]:
        t = self._ensure(collection)
        if symbol is None:
            rows = self.con.execute(f'SELECT id, data FROM "{t}"').fetchall()
        else:
            rows = self.con.execute(f'SELECT id, data FROM "{t}" WHERE symbol=?', [symbol]).fetchall()
        return [{"id": r[0], **json.loads(r[1])} for r in rows]

    def get_bars(self, key: str) -> list[dict]:
        # 바의 symbol 컬럼엔 소스심볼(^GSPC 등)이 들어가므로, 내부 key로 조회하려면 JSON에서 뽑는다
        # (symbol 컬럼으로 조회하면 key≠symbol이라 항상 빈 결과 — 버그 회귀).
        rows = self.con.execute(
            "SELECT id, data FROM price_bars WHERE json_extract_string(data, '$.key')=? ORDER BY ts",
            [key]).fetchall()
        return [{"id": r[0], **json.loads(r[1])} for r in rows]

    def count(self, collection: str) -> int:
        t = self._ensure(collection)
        return int(self.con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0])

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()
