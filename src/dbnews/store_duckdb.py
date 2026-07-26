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
import pyarrow as pa

_COLS = "(id VARCHAR PRIMARY KEY, symbol VARCHAR, ts VARCHAR, fetched_at VARCHAR, data JSON)"
# 쓰기 스키마(전부 문자열 — data는 JSON을 문자열로 담아 INSERT 시 캐스팅). 컬럼이 전부 None이어도
# 타입 추론이 흔들리지 않게 명시한다. Arrow 벌크 INSERT SELECT 경로에서 쓴다.
_ARROW_SCHEMA = pa.schema([("id", pa.string()), ("symbol", pa.string()), ("ts", pa.string()),
                           ("fetched_at", pa.string()), ("data", pa.string())])


def _str(v):
    """VARCHAR 컬럼에 실을 값 — None은 NULL로 두고 나머지는 문자열로 강제(Arrow 타입 불일치 차단)."""
    return v if v is None or isinstance(v, str) else str(v)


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
        # 앞 네 컬럼은 VARCHAR라 문자열로 강제한다. Arrow 벌크 경로는 타입이 안 맞으면 ArrowTypeError로
        # **배치 전체**를 죽여서 같은 호출의 정상 문서까지 유실시킨다(news_sync는 클라우드 문서를 필드
        # 검증 없이 넘기므로 이상 타입이 실제로 들어올 수 있다). 원본 값은 아래 data JSON에 그대로 남아
        # 비파괴 보존이 깨지지 않는다.
        payload = {k: v for k, v in d.items() if k != "id"}
        return [_str(d["id"]), _str(d.get("symbol") or d.get("key")),
                _str(d.get("date") or d.get("datetime") or d.get("as_of")),
                _str(d.get("fetched_at")),
                json.dumps(payload, default=str, ensure_ascii=False)]

    # ── write 계약(수집기가 호출) — INSERT OR REPLACE라 멱등(이미 있는 id는 덮어씀) ──
    def save_docs(self, collection: str, docs: list[dict]) -> int:
        # Arrow 벌크 경로 — 컬럼 배열을 등록해 INSERT OR REPLACE SELECT로 한 번에 쓴다. DuckDB의
        # executemany는 준비문을 행마다 실행해 대량(수십만~백만 행)에서 병적으로 느리다(실측 878행/s →
        # 1.2M ~23분). Arrow 벡터화 INSERT는 단일 대량 삽입 기준 1.2M을 ~2초에 쓴다(심볼별로 나눠 부르면
        # 그보다 느리다). id PK 충돌은 REPLACE(멱등 유지).
        #
        # 두 가지는 호출자가 알아야 한다(실측 확인).
        #   - **배치 안 중복은 먼저 온 행이 이긴다.** 기존 행과의 충돌은 나중 값으로 덮어쓰지만, 한 번의
        #     호출 안에 같은 id가 두 번 들어오면 남는 것은 먼저 온 행이다. 나중 값이 이겨야 하면 호출자가
        #     미리 접어서 넘겨라.
        #   - **반환값은 입력 문서 수다.** 실제 적재된 행수가 아니다(위 중복 때문에 더 적을 수 있다).
        if not docs:
            return 0
        t = self._ensure(collection)
        cols = list(zip(*(self._row(d) for d in docs)))     # 5개 컬럼(전치)
        tbl = pa.table({"id": list(cols[0]), "symbol": list(cols[1]), "ts": list(cols[2]),
                        "fetched_at": list(cols[3]), "data": list(cols[4])}, schema=_ARROW_SCHEMA)
        self.con.register("_save_docs_tmp", tbl)
        try:
            self.con.execute(f'INSERT OR REPLACE INTO "{t}" SELECT * FROM _save_docs_tmp')
        finally:
            self.con.unregister("_save_docs_tmp")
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
