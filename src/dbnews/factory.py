"""스토어 팩터리 — env `DBNEWS_DUCKDB` 경로의 DuckDBStore를 만든다(단일 진입점).

수집기·news_sync는 모두 이 팩터리로 스토어를 얻는다 — 저장 백엔드 교체점(newsstore는 Firestore,
여기선 DuckDB)이 한 곳에 모인다.
"""
from __future__ import annotations
import os

from .store_duckdb import DuckDBStore


def make_store() -> DuckDBStore:
    path = os.environ.get("DBNEWS_DUCKDB", "data/store.duckdb")
    return DuckDBStore(path)
