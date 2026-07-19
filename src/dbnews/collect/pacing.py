"""동시 실행 + 초당 호출 페이싱 — FMP 분당 한도(750/분=12.5/s) 아래로 처리량을 올린다.

순차 fetch는 왕복 지연에 묶여 ~4콜/s가 한계다(1콜 ~0.25s). HTTP는 I/O 대기라, 스레드풀로 여러 콜을
동시에 띄우면 처리량이 오른다. 다만 무제한 동시성은 레이트리밋(429)을 부르니, 토큰버킷 페이서로 전체
호출을 rate_per_sec로 제한한다(안전방). I/O만 병렬화하고 결과는 입력 순서로 돌려줘, 호출부가 순서대로
단일 writer(DuckDB)로 적재하게 한다 — 쓰기 경합이 없다. 개별 호출 예외는 결과 슬롯에 담아 반환한다
(fail-soft — 호출부가 슬롯별로 처리).
"""
from __future__ import annotations
import threading
import time
from concurrent.futures import ThreadPoolExecutor


class _Pacer:
    """토큰버킷(간격 페이싱) — acquire마다 rate_per_sec 간격의 다음 슬롯을 배정하고 그때까지 잔다.
    슬롯 계산만 락으로 감싸고 sleep은 락 밖에서 해, 여러 스레드가 서로 다른 슬롯으로 스태거된다."""
    def __init__(self, rate_per_sec: float):
        self._interval = 1.0 / rate_per_sec if rate_per_sec and rate_per_sec > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if not self._interval:
            return
        with self._lock:
            slot = max(time.monotonic(), self._next)
            self._next = slot + self._interval
        delay = slot - time.monotonic()
        if delay > 0:
            time.sleep(delay)


def paced_map(fn, items, *, rate_per_sec: float, max_workers: int) -> list:
    """items 각각에 fn(item)을 동시(최대 max_workers 스레드) 실행하되, 전체 호출을 rate_per_sec로 페이싱.

    반환 = items 순서에 정렬된 결과 리스트(ThreadPoolExecutor.map은 순서 보존). fn이 예외를 던지면 그
    자리에 예외 객체를 담는다(fail-soft — 호출부가 isinstance(r, Exception)로 걸러 처리)."""
    items = list(items)
    if not items:
        return []
    pacer = _Pacer(rate_per_sec)

    def _one(it):
        pacer.wait()
        try:
            return fn(it)
        except Exception as e:              # 예외를 결과로 담아 반환(호출부가 슬롯별 처리)
            return e

    workers = max(1, min(max_workers, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(_one, items))
