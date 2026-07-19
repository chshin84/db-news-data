"""팩터·펀더멘털 수집 엔진 — 스펙 선택·문서 빌드·shape별 디스패치. HTTP 주입(fake)이라 네트워크 불요."""
import json
from pathlib import Path

import pytest

from dbnews.collect.factors import (FactorSpec, SPECS, specs_for, build_docs,
                                       run_factor_pass)

REPO = Path(__file__).resolve().parents[1]
FIX = REPO / "tests" / "fixtures"
FA = "2026-07-13T00:00:00+00:00"
CAP = "20260713"


def _fix(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ─────────────────────────────── SPECS / specs_for ───────────────────────────────

def test_specs_cover_contract_collections():
    # 수집 대상 컬렉션이 전부 스펙에 있다 — 이름이 조용히 빠지면 안 된다.
    # grades_consensus는 제거됨(grades_history 월별 PIT가 커버).
    keys = {s.key for s in SPECS}
    assert {"ratios", "income", "balance", "cashflow", "prices_eod", "market_cap",
            "grades_history", "profiles", "estimates", "price_targets"} == keys
    assert "grades_consensus" not in keys


def test_specs_shapes_and_cadences_are_valid():
    for s in SPECS:
        assert s.shape in {"history", "asof", "snapshot"}
        assert s.cadence in {"daily", "weekly"}
    # cadence는 "얼마나 자주 바뀌나"의 판단이라 shape와 기계적으로 묶이지 않는다(prices_eod·market_cap은
    # history지만 매일 바뀌어 daily). 대신 매일 값이 바뀌는 것들이 daily에 있는지 확인한다.
    daily = {s.key for s in SPECS if s.cadence == "daily"}
    assert {"estimates", "prices_eod", "market_cap"} <= daily     # 매일 갱신 대상
    assert {"income", "balance", "cashflow", "ratios"} & daily == set()   # 재무제표는 daily 아님


def test_specs_for_selects_by_cadence():
    # specs_for는 cadence로 정확히 거른다.
    assert {s.key for s in specs_for("daily")} == {s.key for s in SPECS if s.cadence == "daily"}
    assert {s.key for s in specs_for("weekly")} == {s.key for s in SPECS if s.cadence == "weekly"}
    assert "prices_eod" in {s.key for s in specs_for("daily")}    # EOD 가격은 매일
    assert "ratios" in {s.key for s in specs_for("weekly")}       # 재무비율은 주간
    assert len(specs_for("all")) == len(SPECS)


def test_specs_for_fails_loud_on_bad_cadence():
    with pytest.raises(ValueError, match="cadence"):
        specs_for("hourly")


# ─────────────────────────────── build_docs ───────────────────────────────

INCOME = FactorSpec("income", "income-statement", "history", "weekly", {"period": "annual"})
ESTIMATES = FactorSpec("estimates", "analyst-estimates", "asof", "weekly", {"period": "annual"})
PROFILE = FactorSpec("profiles", "profile", "snapshot", "weekly")


def test_build_docs_history_one_doc_per_row_with_date_id():
    docs = build_docs(INCOME, "AAPL", _fix("fmp_income_aapl.json"), capture_date=CAP, fetched_at=FA)
    ids = [d["id"] for d in docs]
    assert "AAPL__20250927" in ids and "AAPL__20240928" in ids      # id = {symbol}__{행 date}
    d0 = next(d for d in docs if d["id"] == "AAPL__20250927")
    assert d0["symbol"] == "AAPL" and d0["source"] == "fmp" and d0["fetched_at"] == FA
    assert d0["revenue"] == 416200000000                            # FMP 스키마 그대로 실림


def test_build_docs_history_drops_rows_without_date():
    raw = [{"date": "2025-09-27", "revenue": 1}, {"revenue": 2}, {"date": None, "revenue": 3}]
    docs = build_docs(INCOME, "AAPL", raw, capture_date=CAP, fetched_at=FA)
    assert [d["id"] for d in docs] == ["AAPL__20250927"]


def test_build_docs_asof_whole_response_keyed_by_capture_date():
    raw = [{"date": "2030-09-27", "epsAvg": 8.1}, {"date": "2031-09-27", "epsAvg": 8.9}]
    docs = build_docs(ESTIMATES, "AAPL", raw, capture_date=CAP, fetched_at=FA)
    assert len(docs) == 1
    assert docs[0]["id"] == "AAPL__20260713" and docs[0]["as_of"] == CAP
    assert docs[0]["data"] == raw and docs[0]["symbol"] == "AAPL"   # 응답 전체 보존(velocity 캡처)


def test_build_docs_asof_empty_response_makes_no_doc():
    assert build_docs(ESTIMATES, "AAPL", [], capture_date=CAP, fetched_at=FA) == []
    assert build_docs(ESTIMATES, "AAPL", None, capture_date=CAP, fetched_at=FA) == []


def test_build_docs_snapshot_keyed_by_symbol():
    raw = [{"symbol": "AAPL", "sector": "Technology"}]
    docs = build_docs(PROFILE, "AAPL", raw, capture_date=CAP, fetched_at=FA)
    assert docs == [{"id": "AAPL", "symbol": "AAPL", "source": "fmp",
                     "fetched_at": FA, "data": raw}]
    assert build_docs(PROFILE, "AAPL", [], capture_date=CAP, fetched_at=FA) == []


# ─────────────────────────────── run_factor_pass (shape 디스패치) ───────────────────────────────

class _Store:
    def __init__(self):
        self.docs = {}          # collection -> {id: doc}
        self.snaps = {}         # collection -> {id: doc}
    def filter_new_ids_in(self, col, ids):
        have = self.docs.get(col, {})
        return [i for i in ids if i not in have]
    def save_docs(self, col, docs):
        d = self.docs.setdefault(col, {})
        for x in docs:
            d[x["id"]] = x
        return len(docs)
    def save_snapshot(self, col, doc_id, data):
        self.snaps.setdefault(col, {})[doc_id] = data


def _fetch(mapping):
    # mapping: spec.key -> raw. 없으면 [].
    def f(spec, symbol):
        return mapping.get(spec.key, [])
    return f


def test_run_factor_pass_dispatches_by_shape():
    store = _Store()
    specs = [INCOME, ESTIMATES, PROFILE]
    fetch = _fetch({
        "income": [{"date": "2025-09-27", "revenue": 1}],
        "estimates": [{"date": "2030-09-27", "epsAvg": 8.1}],
        "profiles": [{"symbol": "AAPL", "sector": "Tech"}],
    })
    counts = run_factor_pass(store, fetch, ["AAPL"], specs, capture_date=CAP, fetched_at=FA)
    assert counts == {"income": 1, "estimates": 1, "profiles": 1}
    assert "AAPL__20250927" in store.docs["income"]          # history → save_docs
    assert "AAPL__20260713" in store.docs["estimates"]       # asof → save_docs(캡처일 키)
    assert store.snaps["profiles"]["AAPL"]["data"][0]["sector"] == "Tech"   # snapshot → save_snapshot


def test_run_factor_pass_history_writes_only_new_rows():
    store = _Store()
    fetch = _fetch({"income": [{"date": "2025-09-27", "revenue": 1}]})
    first = run_factor_pass(store, fetch, ["AAPL"], [INCOME], capture_date=CAP, fetched_at=FA)
    second = run_factor_pass(store, fetch, ["AAPL"], [INCOME], capture_date=CAP, fetched_at=FA)
    assert first == {"income": 1} and second == {"income": 0}    # dedup — 같은 행 재적재 안 함


# 배당조정 가격은 분할·신규배당 때 과거 전체가 재조정된다 — refresh 스펙은 같은 날짜 행을
# 새 조정값으로 덮어써야 한다(dedup으로 스킵하면 과거가 stale해져 조정 지점에서 시계열이 끊긴다).
PRICES_EOD = FactorSpec("prices_eod", "historical-price-eod/dividend-adjusted",
                        "history", "weekly", refresh=True)


def test_run_factor_pass_refresh_overwrites_history_rows():
    store = _Store()
    run_factor_pass(store, _fetch({"prices_eod": [{"date": "2026-07-17", "adjClose": 100}]}),
                    ["A"], [PRICES_EOD], capture_date=CAP, fetched_at=FA)
    counts = run_factor_pass(store, _fetch({"prices_eod": [{"date": "2026-07-17", "adjClose": 50}]}),
                             ["A"], [PRICES_EOD], capture_date=CAP, fetched_at=FA)   # 분할 후 재조정
    assert store.docs["prices_eod"]["A__20260717"]["adjClose"] == 50   # 과거 행이 새 조정값으로 덮어써짐
    assert counts == {"prices_eod": 1}                                 # refresh는 매 런 전량 write


def test_no_spec_uses_daily_refresh():
    # refresh(전량 덮어쓰기)는 대량 테이블에서 DuckDB executemany가 병적으로 느려(실측 123만행 >10분)
    # 매일 돌리면 안 된다. prices_eod는 dedup-append(새 바만)로 되돌렸다 — 분할 재조정은 별도(주간·효율적 벌크).
    # refresh 메커니즘 자체는 test_run_factor_pass_refresh_overwrites_history_rows가 소량으로 검증한다.
    assert all(not s.refresh for s in SPECS)


def test_run_factor_pass_one_failure_does_not_block_others():
    store = _Store()

    def fetch(spec, symbol):
        if symbol == "BAD":
            raise RuntimeError("network")
        return [{"date": "2025-09-27", "revenue": 1}]

    counts = run_factor_pass(store, fetch, ["BAD", "AAPL"], [INCOME], capture_date=CAP, fetched_at=FA)
    assert counts == {"income": 1}                              # BAD 실패가 AAPL을 막지 않음


def test_run_factor_pass_iterates_universe_times_specs():
    store = _Store()
    fetch = _fetch({"income": [{"date": "2025-09-27", "revenue": 1}],
                    "profiles": [{"symbol": "X", "sector": "S"}]})
    counts = run_factor_pass(store, fetch, ["AAPL", "MSFT"], [INCOME, PROFILE],
                             capture_date=CAP, fetched_at=FA)
    assert counts == {"income": 2, "profiles": 2}              # 2 심볼 × 2 스펙
