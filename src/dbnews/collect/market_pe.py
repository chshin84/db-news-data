"""섹터·산업 P/E 수집 — 엔트리포인트가 주입한 fetch로 받은 P/E를 문서로 옮겨 DuckDB에 적재한다.
(어느 FMP 엔드포인트를 쓰는지의 SSOT는 entrypoints/run_market_pe.py다.)

종목별이 아니라 시장 전체다 — 그 날짜·거래소의 섹터/산업 "묶음 P/E"(그 분류 전체의 집계 P/E)를 준다.
개별 종목 P/E(estimates·순이익에서 도출)와 별개로, FMP가 섹터·산업 레벨 P/E를 이미 계산해 시계열로 준다.
후행(trailing) P/E다. HTTP는 주입(테스트 fake) — 이 모듈은 응답을 문서로 옮기는 것만 한다.

섹터와 산업은 구조가 같아(키 이름만 sector↔industry) 한 함수로 공용한다.
저장: sector_pe/{sector}__{exchange}__{date}, industry_pe/{industry}__{exchange}__{date}.
과거 날짜의 P/E는 확정값이라 새 (분류,거래소,날짜)만 write(dedup). pe=0(데이터 없음)·키/날짜 누락은 드롭.
"""
from __future__ import annotations
import logging
import re

log = logging.getLogger("dbnews.collect.market_pe")


def _date_key(v) -> str | None:
    d = re.sub(r"\D", "", v)[:8] if isinstance(v, str) else ""
    return d or None


def collect_pe(store, fetch, *, table: str, key_field: str,
               exchanges: list[str], fetched_at: str) -> int:
    """fetch(exchange) -> [{date, <key_field>, exchange, pe}]. table/key_field로 섹터·산업 공용.

    key_field는 "sector" | "industry". id={분류}__{거래소}__{YYYYMMDD}. 새 id만 적재(dedup).
    pe가 0/None이거나 분류·날짜가 없는 행은 드롭(fail-soft). 개별 거래소 fetch 실패는 스킵(나머지는 계속).
    반환 = 이번에 새로 적재한 행 수."""
    total = 0
    for exch in exchanges:
        try:
            rows = fetch(exch)
        except Exception as e:                   # 그 거래소만 스킵 — 다른 거래소·다음 실행은 계속
            log.warning("%s fetch %s 실패: %s", table, exch, e)
            continue
        docs = []
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            key, dk, pe = r.get(key_field), _date_key(r.get("date")), r.get("pe")
            if not key or dk is None or not pe:  # pe=0/None(데이터 없음)·분류/날짜 누락 드롭
                continue
            docs.append({"id": f"{key}__{r.get('exchange', exch)}__{dk}",
                         "symbol": key, "source": "fmp", "fetched_at": fetched_at, **r})
        if not docs:
            continue
        new = set(store.filter_new_ids_in(table, [d["id"] for d in docs]))
        n = store.save_docs(table, [d for d in docs if d["id"] in new])
        total += n
        log.info("%s %s: %d new row(s) (of %d)", table, exch, n, len(docs))
    return total
