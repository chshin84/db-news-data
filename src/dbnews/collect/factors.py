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

from .pacing import paced_map, _Pacer

log = logging.getLogger("dbnews.collect.factors")


@dataclass(frozen=True)
class FactorSpec:
    key: str                        # Firestore 컬렉션명 = 계약의 컬렉션
    endpoint: str                   # FMP /stable/ 뒤 경로
    shape: str                      # "history" | "asof" | "snapshot"
    cadence: str                    # "daily" | "weekly" — 엔트리포인트가 선택
    params: dict = field(default_factory=dict)   # 심볼 외 고정 파라미터(period=annual 등)
    lookback_days: int = 0          # >0이면 엔트리포인트가 from/to를 계산해 붙인다. 조회 창을 날짜로
                                    # 지정해야 하는 엔드포인트용 — limit으로는 안 늘어나는 것들이 있다.
    date_field: str = "date"        # history에서 행의 날짜 필드
    refresh: bool = False           # history 전량 덮어쓰기(dedup 안 함). 과거 값이 재계산되는 시계열용
                                    # — 배당조정 가격은 분할·신규배당 때 과거 전체가 재조정되므로 새 날짜만
                                    # 붙이면 조정 지점에서 시계열이 끊긴다. refresh면 매 런 전체를 덮어써 재조정 반영.


# 수집 대상 SSOT — 이 리스트가 팩터 컬렉션(DuckDB 테이블)을 정한다.
#
# cadence는 **"나중에 받아도 되는가"**로 가른다. "얼마나 자주 바뀌나"가 아니다 — 자주 바뀌어도 과거를
# 통째로 돌려주는 엔드포인트는 걸러 불러도 손실이 없기 때문이다. 로컬 DuckDB라 dedup-read는 무료이고
# 남는 비용은 FMP 콜뿐인데, 종목별 1콜 구조라(벌크 엔드포인트는 이 구독에서 402) 스펙 하나가 곧 1,000콜이다.
#   - daily : 오늘 안 받으면 잃거나, 오늘 값이 곧 쓸모인 것.
#             · estimates·price_targets — as-of 스냅샷이라 **백필 불가**. FMP는 과거 컨센을 안 준다
#               (실측: 캡처일 사이에 유니버스의 13~29%가 갱신되고 주말은 0이다).
#             · profiles — 섹터·산업 분류의 as-of라 마찬가지로 백필 불가.
#             · prices_eod — 백필은 되지만 "오늘 살 만한가"를 보려면 당일 종가가 필요하다.
#   - weekly: 부르면 과거 시계열이 통째로 오므로 걸러 불러도 잃지 않는 것 — 재무제표·등급 이력·시총.
# run_daily가 평일에는 cadence=daily로, 토요일에는 all로 부른다(entrypoints/run_daily.py가 그 배선의 SSOT).
#
# HISTORY_LIMIT — FMP 재무 엔드포인트는 limit을 안 주면 **5행만** 준다(실측 2026-07-26). 티어 상한이
# 아니라 API 기본값이라, 명시하지 않으면 심볼당 5개 회계연도로 조용히 잘린다. 그러면 월별로 랭크를 다시
# 매겨도 팩터 값은 1년에 한 번만 바뀌어 백테스트의 독립 관측이 다섯 개에 그친다(다운스트림 실측: 자유도 4).
# 20이면 분기는 5년, 연간은 20년이라 필요한 3년 창에 여유가 충분하다. 콜 수는 늘지 않고 행 수만 늘며,
# 언제든 다시 받을 수 있는 값이라(백필 가능) 부족하면 키우면 된다.
HISTORY_LIMIT = 20

# limit을 안 주면 5행으로 잘리는 엔드포인트(실측 2026-07-26). 다른 history 엔드포인트는 기본으로도
# 전체 이력을 준다 — 세그먼트는 인자 없이 2010년까지 왔다. 그래서 "전부 limit을 달아라"가 아니라
# 잘리는 것만 명시하고, 그 목록을 테스트가 강제한다.
TRUNCATING_ENDPOINTS = {"ratios", "income-statement", "balance-sheet-statement", "cash-flow-statement"}

# 시총은 limit이 안 먹고 날짜 범위로만 창이 열린다(실측: 인자 없거나 limit만 주면 62행 3개월,
# from/to를 주면 768행 3년). 팩터 창을 3년으로 잡아 그만큼 받는다.
MARKET_CAP_LOOKBACK_DAYS = 365 * 3

SPECS: list[FactorSpec] = [
    # ── daily: 백필 불가이거나 당일 값이 곧 쓸모인 것 ──
    # asof(캡처일 스냅샷) — 백필 불가라 매일 캡처해야 리비전 시계열이 남는다.
    # 컨센서스는 EPS 한 줄이 아니라 매출·EBITDA·EBIT·순이익·판관비를 각각 Low/Avg/High와 애널리스트 수까지
    # 담는다. 연간과 분기를 둘 다 받는 이유는 분기 실적발표와 맞물려야 "발표 대 컨센" 비교가 되기 때문이다
    # (연간 컨센을 분기 실적에 대면 기간이 어긋난다).
    # limit은 일부러 안 준다 — 기본값으로도 전망 구간이 온전히 오고(연간 2030년·분기 2028년까지),
    # 늘어나는 것은 변하지 않는 과거뿐이라 캡처일마다 그것을 복사하게 된다.
    FactorSpec("estimates", "analyst-estimates", "asof", "daily", {"period": "annual"}),
    FactorSpec("estimates_q", "analyst-estimates", "asof", "daily", {"period": "quarter"}),
    FactorSpec("price_targets", "price-target-consensus", "asof", "daily"),
    # prices_eod는 refresh=전량 덮어쓰기(분할·배당 재조정 반영). 쓰기가 Arrow 벌크라 매일 전량도 감당된다
    # (다만 이 경로는 심볼별로 나눠 쓰므로 단일 대량 삽입보다는 느리다 — 정밀 수치는 여기 박지 않는다).
    FactorSpec("prices_eod", "historical-price-eod/dividend-adjusted", "history", "daily", refresh=True),
    # ── weekly: 부르면 과거가 통째로 오므로 걸러 불러도 잃지 않는 것 ──
    FactorSpec("market_cap", "historical-market-capitalization", "history", "weekly",
               lookback_days=MARKET_CAP_LOOKBACK_DAYS),
    # 재무 4종은 연간과 분기를 **둘 다** 받는다. 분기는 별도 테이블(_q)로 나눈다 — 대부분의 기업에서
    # 4분기 기말과 회계연도 기말이 같은 날짜라, 한 테이블에 담으면 id({심볼}__{기말})가 충돌해 한쪽이
    # 조용히 사라진다(실측: AAPL 2025-09-27, MSFT 2025-06-30). payload의 period 필드로도 구분되지만
    # 그건 충돌한 뒤의 이야기라 애초에 부딪히지 않게 나눈다.
    FactorSpec("ratios", "ratios", "history", "weekly", {"period": "annual", "limit": HISTORY_LIMIT}),
    FactorSpec("income", "income-statement", "history", "weekly",
               {"period": "annual", "limit": HISTORY_LIMIT}),
    FactorSpec("balance", "balance-sheet-statement", "history", "weekly",
               {"period": "annual", "limit": HISTORY_LIMIT}),
    FactorSpec("cashflow", "cash-flow-statement", "history", "weekly",
               {"period": "annual", "limit": HISTORY_LIMIT}),
    FactorSpec("ratios_q", "ratios", "history", "weekly",
               {"period": "quarter", "limit": HISTORY_LIMIT}),
    FactorSpec("income_q", "income-statement", "history", "weekly",
               {"period": "quarter", "limit": HISTORY_LIMIT}),
    FactorSpec("balance_q", "balance-sheet-statement", "history", "weekly",
               {"period": "quarter", "limit": HISTORY_LIMIT}),
    FactorSpec("cashflow_q", "cash-flow-statement", "history", "weekly",
               {"period": "quarter", "limit": HISTORY_LIMIT}),
    # 세그먼트 매출 — "그 종목에서 무엇이 중요한가"가 종목마다·시기마다 다른 문제를 여기서 다룬다.
    # 손익계산서 한 줄로는 안 보이는 것들이다(AAPL의 iPhone·Service·중화권, NVDA의 데이터센터 등).
    # payload의 data가 분류명→금액 dict라 분류 집합 자체가 종목마다 다르고 시간이 지나며 바뀐다.
    # 그대로 JSON에 보존하고 무엇을 볼지는 다운스트림이 고른다. 인자 없이 2010년까지 온다.
    FactorSpec("segment_product", "revenue-product-segmentation", "history", "weekly",
               {"period": "quarter"}),
    FactorSpec("segment_geo", "revenue-geographic-segmentation", "history", "weekly",
               {"period": "quarter"}),
    FactorSpec("grades_history", "grades-historical", "history", "weekly"),   # 월별 등급수 PIT 시계열
    # profiles는 asof(캡처일별 누적) — 섹터·산업 분류가 여기 들어 있고, 덮어쓰면 과거 횡단면에 오늘의
    # 분류를 주입하게 된다(섹터 재분류·사업 전환 종목에서 미래 정보다). 소급 복구가 안 되므로 daily이며,
    # 하루씩 굳기 전에 쌓는다. 비용은 하루 1,019행이다.
    FactorSpec("profiles", "profile", "asof", "daily"),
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
                    per_minute: float = 600.0, max_workers: int = 8, pacer=None) -> dict:
    """universe × specs를 돌며 fetch→build_docs→store 적재. 반환={컬렉션: 쓴 수}.

    fetch(spec, symbol) -> 파싱된 JSON(주입 HTTP). universe fetch를 **동시+분당 윈도우 페이싱**한다
    (paced_map, 분당 per_minute건·최대 max_workers 스레드) — 순차 왕복지연을 벗어나 FMP 분당 한도(750/분)
    아래에서 처리량을 올린다. **레이트 예산은 실행 전체에서 하나를 공유한다** — 스펙마다 페이서를 새로
    만들면 60초 윈도우가 리셋돼 스펙 경계에서 한도를 넘는다(pacing.paced_map의 주석에 실측 근거).
    **fetch만 병렬**이고 store 적재는 메인 스레드 단일 writer라 경합이 없다.
    개별 (spec, symbol) 실패는 스킵(fail-soft — paced_map이 예외를 슬롯에 담아 반환).
    - history : 새 id만 save_docs(filter_new_ids_in로 dedup — 백필 write 비용 절감).
                단 spec.refresh면 dedup 없이 전량 덮어쓰기(배당조정 재계산 반영).
    - asof    : save_docs(같은 캡처일 id 덮어씀 — 하루 중 재실행 멱등).
    - snapshot: save_snapshot(symbol 덮어쓰기)."""
    counts: dict[str, int] = {}
    if pacer is None:                        # 실행 전체가 함께 쓸 예산을 여기서 한 번만 만든다
        pacer = _Pacer(per_minute)
    for spec in specs:
        raws = paced_map(lambda symbol: fetch(spec, symbol), universe,
                         pacer=pacer, max_workers=max_workers)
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
