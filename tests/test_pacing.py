"""paced_map — 순서 보존·예외 슬롯 담기·동시 실행(순차보다 빠름). 타이트한 시간 단언은 회피(플레이키)."""
import time

from dbnews.collect.pacing import paced_map


def test_paced_map_preserves_input_order():
    assert paced_map(lambda x: x * 2, [1, 2, 3, 4], per_minute=1_000_000, max_workers=4) == [2, 4, 6, 8]


def test_paced_map_captures_exceptions_per_item():
    def f(x):
        if x == 2:
            raise ValueError("boom")
        return x

    res = paced_map(f, [1, 2, 3], per_minute=1_000_000, max_workers=4)
    assert res[0] == 1 and isinstance(res[1], ValueError) and res[2] == 3   # 예외는 그 자리에 객체로


def test_paced_map_empty():
    assert paced_map(lambda x: x, [], per_minute=600, max_workers=4) == []


def test_paced_map_runs_concurrently_faster_than_sequential():
    def slow(x):
        time.sleep(0.1)
        return x

    t = time.monotonic()
    res = paced_map(slow, list(range(8)), per_minute=1_000_000, max_workers=8)
    elapsed = time.monotonic() - t
    assert res == list(range(8))
    assert elapsed < 0.5        # 순차면 0.8s+, 8워커 동시면 ~0.1s (느슨한 상한)
