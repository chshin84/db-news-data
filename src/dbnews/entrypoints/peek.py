"""DuckDB 훑어보기 — 테이블별 행 수 + 샘플 몇 건. `docker compose run --rm peek`.

가장 가벼운 확인 도구(설치 불요). 상세 탐색은 DuckDB CLI나 GUI 클라이언트로 data/store.duckdb를 직접 연다.
"""
from __future__ import annotations
import os

import duckdb


def main() -> int:
    path = os.environ.get("DBNEWS_DUCKDB", "data/store.duckdb")
    con = duckdb.connect(path, read_only=True)
    tables = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
    if not tables:
        print(f"(빈 DB: {path} — 아직 수집 전)")
        return 0
    print(f"DuckDB: {path} — 테이블 {len(tables)}개\n")
    for t in sorted(tables):
        n = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
        print(f"■ {t}: {n:,} rows")
        for row in con.execute(f'SELECT id, symbol, ts FROM "{t}" LIMIT 3').fetchall():
            print(f"    id={row[0]}  symbol={row[1]}  ts={row[2]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
