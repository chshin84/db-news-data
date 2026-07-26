"""팩터·펀더멘털 수집 엔진 — 스펙 선택·문서 빌드·shape별 디스패치. HTTP 주입(fake)이라 네트워크 불요."""
import json
import time
from pathlib import Path

import pytest

from dbnews.collect.factors import (FactorSpec, SPECS, TRUNCATING_ENDPOINTS,
                                       specs_for, build_docs, run_factor_pass)
from dbnews.collect.pacing import _Pacer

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
    assert {"ratios", "income", "balance", "cashflow",
            "ratios_q", "income_q", "balance_q", "cashflow_q",
            "segment_product", "segment_geo",
            "prices_eod", "market_cap",
            "grades_history", "profiles", "estimates", "estimates_q", "price_targets"} == keys
    assert "grades_consensus" not in keys


def test_run_factor_pass_shares_one_rate_budget_across_specs():
    """레이트 예산은 실행 전체에서 하나다 — 스펙마다 페이서를 새로 만들면 윈도우가 리셋돼 경계에서 넘친다.

    실측(2026-07-26 전량 패스): 스펙마다 리셋된 탓에 앞 스펙의 잔여 400콜과 다음 스펙의 첫 600콜이 한
    윈도우에 겹쳐 1,000콜이 들어갔고, FMP 한도 750을 넘긴 250콜이 스펙마다 429로 잘려 나갔다.
    기대 개수를 박지 않고 '한 윈도우 예산을 넘지 않는다'는 불변식으로 검증한다."""
    budget, window = 4, 0.4
    specs = [FactorSpec(f"tbl{i}", "ep", "history", "daily") for i in range(3)]
    universe = ["A", "B", "C"]                      # 3 스펙 × 3 심볼 = 9콜, 예산은 윈도우당 4
    stamps = []
    start = time.monotonic()

    def fetch(spec, symbol):
        stamps.append(time.monotonic() - start)
        return [{"date": "2026-01-01", "value": 1}]

    run_factor_pass(_Store(), fetch, universe, specs, capture_date=CAP, fetched_at=FA,
                    pacer=_Pacer(per_minute=budget, window_sec=window), max_workers=2)
    in_first_window = sum(1 for t in stamps if t < window)
    assert len(stamps) == len(specs) * len(universe)     # 전부 실행되긴 한다
    assert in_first_window <= budget, f"첫 윈도우에 {in_first_window}콜 — 예산 {budget} 초과"


def test_spec_keys_are_unique():
    """key는 곧 테이블명이라 겹치면 서로 덮어쓴다 — 같은 엔드포인트를 period만 바꿔 여러 번 쓰므로 특히."""
    keys = [s.key for s in SPECS]
    assert len(keys) == len(set(keys))


def test_quarterly_financials_live_in_separate_tables():
    """분기는 연간과 다른 테이블에 담는다 — 같은 테이블이면 4분기 기말과 회계연도 기말이 같은 날짜라
    id({심볼}__{기말})가 충돌해 한쪽이 조용히 사라진다."""
    by_key = {s.key: s for s in SPECS}
    for annual in ("ratios", "income", "balance", "cashflow"):
        q = by_key[f"{annual}_q"]
        assert by_key[annual].endpoint == q.endpoint            # 같은 엔드포인트
        assert by_key[annual].params["period"] == "annual"
        assert q.params["period"] == "quarter"
        assert by_key[annual].key != q.key                      # 다른 테이블


def test_truncating_endpoints_request_explicit_limit():
    """5행으로 잘리는 엔드포인트는 limit을 명시해야 한다.

    asof 스펙은 제외한다. 기본값으로도 전망 구간이 온전히 오고, 캡처일마다 응답 전체를 한 문서로 담는
    구조라 limit을 키우면 변하지 않는 과거를 매일 복사하게 된다."""
    for s in SPECS:
        if s.shape == "history" and s.endpoint in TRUNCATING_ENDPOINTS:
            assert s.params.get("limit"), f"{s.key}에 limit이 없다 — 기본 5행으로 잘린다"


def test_consensus_is_captured_for_both_periods():
    """컨센서스는 연간과 분기를 둘 다 받아야 한다 — 분기 실적발표와 기간이 맞아야 비교가 된다."""
    periods = {s.params.get("period") for s in SPECS if s.endpoint == "analyst-estimates"}
    assert periods == {"annual", "quarter"}
    for s in SPECS:
        if s.endpoint == "analyst-estimates":
            assert s.shape == "asof" and s.cadence == "daily"   # 백필 불가


def test_segment_revenue_is_collected():
    """세그먼트 매출은 종목마다 다른 '중요한 항목'을 담는 유일한 소스다."""
    by_ep = {s.endpoint: s for s in SPECS}
    for ep in ("revenue-product-segmentation", "revenue-geographic-segmentation"):
        assert ep in by_ep, f"{ep} 스펙이 없다"
        assert by_ep[ep].params.get("period") == "quarter"      # 분기 실적과 맞물려야 한다


def test_profiles_accumulates_by_capture_date():
    """profiles는 덮어쓰기가 아니라 캡처일별 누적이어야 한다 — 섹터 분류를 과거에 소급 주입하지 않는다."""
    profiles = next(s for s in SPECS if s.key == "profiles")
    assert profiles.shape == "asof"


def test_specs_shapes_and_cadences_are_valid():
    for s in SPECS:
        assert s.shape in {"history", "asof", "snapshot"}
        assert s.cadence in {"daily", "weekly"}


def test_non_backfillable_specs_are_daily():
    """as-of 스냅샷은 전부 daily여야 한다 — 오늘 안 받으면 그날 값이 영영 없다(FMP가 과거를 안 준다)."""
    for s in SPECS:
        if s.shape == "asof":
            assert s.cadence == "daily", f"{s.key}는 백필 불가인데 daily가 아니다"


def test_backfillable_history_is_weekly_except_prices():
    """부르면 과거가 통째로 오는 것은 weekly로 둔다 — 걸러 불러도 잃지 않기 때문이다.
    prices_eod만 예외인데, 백필은 되지만 당일 종가가 매매 판단에 쓰이기 때문이다."""
    daily = {s.key for s in SPECS if s.cadence == "daily"}
    assert {"income", "balance", "cashflow", "ratios", "market_cap"} & daily == set()
    assert "prices_eod" in daily


def test_market_cap_uses_date_window_not_limit():
    """시총은 limit이 안 먹고 날짜 범위로만 창이 열린다(실측: limit만 주면 3개월, from/to면 3년)."""
    mc = next(s for s in SPECS if s.key == "market_cap")
    assert mc.lookback_days > 0 and "limit" not in mc.params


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


def test_prices_eod_spec_uses_refresh():
    # 배당조정 재계산 반영은 prices_eod에만 적용(재무제표·등급 이력은 확정값이라 dedup 유지).
    # 쓰기가 Arrow 벌크(1.2M ~2초)라 매일 전량 덮어써도 빠르다.
    assert next(s for s in SPECS if s.key == "prices_eod").refresh is True
    assert all(not s.refresh for s in SPECS if s.key != "prices_eod")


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
