"""동시 실행 + 분당 윈도우 레이트 — FMP 분당 한도(750/분) 아래 안전방으로 처리량을 올린다.

순차 fetch는 왕복 지연에 묶여 느리다(1콜 ~0.25s). HTTP는 I/O 대기라 스레드풀로 동시에 띄우면 처리량이
오른다. 무제한 동시성은 레이트리밋(429)을 부르니, **분당 고정 윈도우** 레이터로 60초당 per_minute건까지만
허용한다(기본 600 = 750 한도 아래 안전방). 초당 스페이싱보다 타이밍 연산·지터가 적다 — 윈도우 안에서는
대기 없이 진행하고, 예산을 소진하면 다음 윈도우까지만 잔다. I/O만 병렬화하고 결과는 입력 순서로 돌려줘
호출부가 순서대로 단일 writer(DuckDB)로 적재하게 한다(쓰기 경합 없음). 개별 호출 예외는 결과 슬롯에
담아 반환한다(fail-soft).
"""
from __future__ import annotations
import threading
import time
from concurrent.futures import ThreadPoolExecutor


class _Pacer:
    """분당 고정 윈도우 — 60초 윈도우마다 최대 per_minute건 허용, 소진되면 다음 윈도우까지 대기.
    윈도우 경계 계산만 락으로 감싸고 sleep은 락 밖에서 한다."""
    def __init__(self, per_minute: float, window_sec: float = 60.0):
        self._max = per_minute
        self._window = window_sec
        self._lock = threading.Lock()
        self._start = 0.0
        self._count = 0
        self._started = False

    def wait(self) -> None:
        if not self._max or self._max <= 0:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                if not self._started or now - self._start >= self._window:
                    self._start = now          # 새 윈도우 시작
                    self._count = 0
                    self._started = True
                if self._count < self._max:
                    self._count += 1
                    return                     # 이 윈도우 예산 안 — 대기 없이 진행
                resume = self._start + self._window
            delay = resume - time.monotonic()  # 예산 소진 — 다음 윈도우까지(락 밖에서 sleep)
            if delay > 0:
                time.sleep(delay)


def paced_map(fn, items, *, per_minute: float | None = None, max_workers: int,
              pacer: "_Pacer | None" = None) -> list:
    """items 각각에 fn(item)을 동시(최대 max_workers 스레드) 실행하되, 호출을 분당 per_minute건으로 제한.

    **pacer를 넘기면 그 예산을 함께 쓴다.** 여러 번 나눠 부르면서 한도를 지켜야 할 때 필요하다 — 호출마다
    새 페이서를 만들면 60초 윈도우가 리셋돼 경계에서 한도의 두 배까지 나갈 수 있다(실측 2026-07-26:
    앞 호출의 잔여 400콜과 다음 호출의 첫 600콜이 한 윈도우에 겹쳐 1,000콜이 들어가 FMP 750 한도를
    250콜 초과했고, 그만큼 429로 잘렸다). pacer를 안 넘기면 이 호출만의 페이서를 새로 만든다.

    반환 = items 순서에 정렬된 결과 리스트(ThreadPoolExecutor.map은 순서 보존). fn이 예외를 던지면 그
    자리에 예외 객체를 담는다(fail-soft — 호출부가 isinstance(r, Exception)로 걸러 처리)."""
    items = list(items)
    if not items:
        return []
    if pacer is None:
        if per_minute is None:
            raise ValueError("per_minute이나 pacer 중 하나는 있어야 한다")
        pacer = _Pacer(per_minute)

    def _one(it):
        pacer.wait()
        try:
            return fn(it)
        except Exception as e:              # 예외를 결과로 담아 반환(호출부가 슬롯별 처리)
            return e

    workers = max(1, min(max_workers, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(_one, items))
