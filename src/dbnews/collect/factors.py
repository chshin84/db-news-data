"""팩터·펀더멘털 수집 엔진 — 다운스트림 백테스트 seam. DuckDB 테이블별 적재(스토어가 주입).

per-symbol 컬렉터들은 구조가 셋 중 하나다(개수의 SSOT는 아래 SPECS). 그래서 컬렉터마다 모듈을 만들지 않고
**선언적 스펙(FactorSpec) + 제네릭 엔진**으로 짠다(DRY). HTTP는 주입(테스트 fake) — 이 모듈은
FMP 응답을 계약 문서 shape로 옮기는 것만 한다(파생 지표는 다운스트림 몫 — 스키마 그대로 저장).

shape:
  - history  : 응답 리스트의 각 행 = 문서 1개. id={symbol}__{행의 date}. 백필 히스토리(재무제표·
               비율·배당조정가·시총·등급이력). 새 행만 write(filter_new_ids_in).
  - asof     : 응답 전체 = 문서 1개. id={symbol}__{캡처일}. §2 백필 불가(추정치·목표가·등급분포)를
               '지금 as-of' 캡처. FMP는 과거값을 안 줘 캡처한 그 시점만 남는다(캡처 주기는 아래 cadence 주석).
  - snapshot : 응답 전체 = 문서 1개. id={symbol} 덮어쓰기. 현재값(profile).
"""
from __future__ import annotations
import logging
import re
from dataclasses import dataclass, field

from .pacing import paced_map

log = logging.getLogger("dbnews.collect.factors")


@dataclass(frozen=True)
class FactorSpec:
    key: str                        # Firestore 컬렉션명 = 계약의 컬렉션
    endpoint: str                   # FMP /stable/ 뒤 경로
    shape: str                      # "history" | "asof" | "snapshot"
    cadence: str                    # "daily" | "weekly" — 엔트리포인트가 선택
    params: dict = field(default_factory=dict)   # 심볼 외 고정 파라미터(period=annual 등)
    date_field: str = "date"        # history에서 행의 날짜 필드
    refresh: bool = False           # history 전량 덮어쓰기(dedup 안 함). 과거 값이 재계산되는 시계열용
                                    # — 배당조정 가격은 분할·신규배당 때 과거 전체가 재조정되므로 새 날짜만
                                    # 붙이면 조정 지점에서 시계열이 끊긴다. refresh면 매 런 전체를 덮어써 재조정 반영.


# 수집 대상 SSOT — 이 리스트가 팩터 컬렉션(DuckDB 테이블)을 정한다.
#
# cadence는 "얼마나 자주 값이 바뀌나"로 스펙을 분류한다(로컬 DuckDB라 dedup-read는 무료 — 남는 비용은 FMP 콜뿐):
#   - daily : 매일 값이 바뀌는 것 — 컨센 추정치(as-of)·목표가·EOD 가격·시총.
#   - weekly: 실적 발표 때만 바뀌는 것 — 재무제표·등급 이력·프로필.
# **운영 정책은 매일 전량 수집이다** — run_daily가 run_factors를 인자 없이 부르고 그 기본값이 cadence=all이라
# 분류와 무관하게 전 스펙을 매일 받는다. cadence는 스펙의 성격을 적어두는 분류로만 남아 있고 운영 경로에서
# 선택되지 않는다(specs_for는 --cadence를 준 수동 실행에서만 갈라진다).
SPECS: list[FactorSpec] = [
    # ── daily: 매일 갱신 ──
    # asof(캡처일 스냅샷) — backfill 불가라 매일 캡처해 시계열(리비전) 축적.
    FactorSpec("estimates", "analyst-estimates", "asof", "daily", {"period": "annual"}),
    FactorSpec("price_targets", "price-target-consensus", "asof", "daily"),
    # history지만 매일 새 값 — EOD 가격·시총.
    # prices_eod는 refresh=전량 덮어쓰기(분할·배당 재조정 반영). 쓰기가 Arrow 벌크라 매일 전량도 감당된다
    # (다만 이 경로는 심볼별로 나눠 쓰므로 단일 대량 삽입보다는 느리다 — 정밀 수치는 여기 박지 않는다).
    FactorSpec("prices_eod", "historical-price-eod/dividend-adjusted", "history", "daily", refresh=True),
    FactorSpec("market_cap", "historical-market-capitalization", "history", "daily"),
    # ── weekly: 실적 때만 바뀜(매일 콜은 낭비) ──
    FactorSpec("ratios", "ratios", "history", "weekly", {"period": "annual"}),
    FactorSpec("income", "income-statement", "history", "weekly", {"period": "annual"}),
    FactorSpec("balance", "balance-sheet-statement", "history", "weekly", {"period": "annual"}),
    FactorSpec("cashflow", "cash-flow-statement", "history", "weekly", {"period": "annual"}),
    FactorSpec("grades_history", "grades-historical", "history", "weekly"),   # 월별 등급수 PIT 시계열
    FactorSpec("profiles", "profile", "snapshot", "weekly"),
    # grades_consensus(grades-consensus, daily 스냅샷)는 제거 — grades_history(월별 PIT)가 커버한다.
]

ALLOWED_SHAPES = {"history", "asof", "snapshot"}
ALLOWED_CADENCES = {"daily", "weekly"}


def specs_for(cadence: str) -> list[FactorSpec]:
    """cadence('daily'|'weekly'|'all') 로 스펙을 고른다. 'all'=전체."""
    if cadence == "all":
        return list(SPECS)
    if cadence not in ALLOWED_CADENCES:
        raise ValueError(f"cadence는 daily|weekly|all 중 하나여야 한다 — {cadence!r}")
    return [s for s in SPECS if s.cadence == cadence]


def _date_key(v) -> str | None:
    """FMP date('2026-07-10' 또는 '2026-07-10 16:00:00')에서 숫자만 뽑아 문서 id 조각으로."""
    digits = re.sub(r"\D", "", v)[:14] if isinstance(v, str) else ""
    return digits or None


def build_docs(spec: FactorSpec, symbol: str, raw, *, capture_date: str,
               fetched_at: str) -> list[dict]:
    """FMP 응답을 계약 shape의 문서 리스트로. 각 문서는 'id' + symbol·source·fetched_at + 페이로드.
    - history : 행별 문서(id={symbol}__{행 date}). 날짜 없는 행은 드롭(fail-soft).
    - asof    : 전체를 한 문서(id={symbol}__{capture_date}), payload=응답 그대로.
    - snapshot: 전체를 한 문서(id={symbol}), payload=응답 그대로.
    capture_date는 숫자만(YYYYMMDD) 넘어온다고 가정(엔트리포인트가 부여)."""
    base = {"symbol": symbol, "source": "fmp", "fetched_at": fetched_at}
    if spec.shape == "history":
        rows = raw if isinstance(raw, list) else []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            dk = _date_key(row.get(spec.date_field))
            if dk is None:
                continue
            out.append({"id": f"{symbol}__{dk}", **base, **row})   # 스키마 그대로 + 메타
        return out
    if spec.shape == "asof":
        if not raw:                                  # 빈 응답은 스냅샷 안 만듦(velocity에 빈 행 금지)
            return []
        return [{"id": f"{symbol}__{capture_date}", **base, "as_of": capture_date, "data": raw}]
    if spec.shape == "snapshot":
        if not raw:
            return []
        return [{"id": symbol, **base, "data": raw}]
    raise ValueError(f"unknown shape {spec.shape!r}")   # SPECS 상수라 실무상 도달 안 함


def run_factor_pass(store, fetch, universe: list[str], specs: list[FactorSpec],
                    *, capture_date: str, fetched_at: str,
                    per_minute: float = 600.0, max_workers: int = 8) -> dict:
    """universe × specs를 돌며 fetch→build_docs→store 적재. 반환={컬렉션: 쓴 수}.

    fetch(spec, symbol) -> 파싱된 JSON(주입 HTTP). 스펙별로 universe fetch를 **동시+분당 윈도우 페이싱**한다
    (paced_map, 분당 per_minute건·최대 max_workers 스레드) — 순차 왕복지연을 벗어나 FMP 분당 한도(750/분)
    아래에서 처리량을 올린다. **fetch만 병렬**이고 store 적재는 메인 스레드 단일 writer라 경합이 없다.
    개별 (spec, symbol) 실패는 스킵(fail-soft — paced_map이 예외를 슬롯에 담아 반환).
    - history : 새 id만 save_docs(filter_new_ids_in로 dedup — 백필 write 비용 절감).
                단 spec.refresh면 dedup 없이 전량 덮어쓰기(배당조정 재계산 반영).
    - asof    : save_docs(같은 캡처일 id 덮어씀 — 하루 중 재실행 멱등).
    - snapshot: save_snapshot(symbol 덮어쓰기)."""
    counts: dict[str, int] = {}
    for spec in specs:
        raws = paced_map(lambda symbol: fetch(spec, symbol), universe,
                         per_minute=per_minute, max_workers=max_workers)
        n = 0
        for symbol, raw in zip(universe, raws):
            if isinstance(raw, Exception):           # fetch 실패(네트워크/타임아웃/응답 이상) — 그 심볼만 스킵
                log.warning("factor fetch %s/%s 실패: %s", spec.key, symbol, raw)
                continue
            docs = build_docs(spec, symbol, raw, capture_date=capture_date, fetched_at=fetched_at)
            if not docs:
                continue
            if spec.shape == "snapshot":
                for d in docs:
                    store.save_snapshot(spec.key, d["id"], {k: v for k, v in d.items() if k != "id"})
                    n += 1
            elif spec.shape == "history":
                if spec.refresh:                     # 전량 덮어쓰기 — 과거 행의 재조정값 반영(배당조정 가격)
                    n += store.save_docs(spec.key, docs)
                else:                                # dedup — 확정 이력(재무제표·등급)은 새 행만
                    new = set(store.filter_new_ids_in(spec.key, [d["id"] for d in docs]))
                    n += store.save_docs(spec.key, [d for d in docs if d["id"] in new])
            else:                                    # asof
                n += store.save_docs(spec.key, docs)
        counts[spec.key] = n
        log.info("factor %s: %d doc(s) across %d symbols", spec.key, n, len(universe))
    return counts
