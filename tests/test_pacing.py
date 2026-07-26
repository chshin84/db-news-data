"""paced_map — 순서 보존·예외 슬롯 담기·동시 실행(순차보다 빠름). 타이트한 시간 단언은 회피(플레이키)."""
import threading
import time

from dbnews.collect.pacing import paced_map, _Pacer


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


# ── 레이트 제한 자체(페이서를 둔 유일한 이유) ──
# 위 테스트들은 per_minute을 무력화한 값으로 불러 예산 소진·다음 윈도우 대기 경로를 한 줄도 밟지 않는다.
# 여기서는 짧은 윈도우로 그 경로를 실제로 통과시킨다. 벽시계 경과가 아니라 호출 카운트로 단언해
# 플레이키를 피한다(모듈 첫 줄 방침).

def test_pacer_does_not_exceed_budget_within_one_window():
    """한 윈도우 안에서는 예산을 초과해 통과시키지 않는다 — 초과분은 다음 윈도우로 밀린다."""
    budget, window = 2, 0.05
    pacer = _Pacer(per_minute=budget, window_sec=window)
    start = time.monotonic()
    passed_in_first_window = 0
    for _ in range(budget * 3):
        pacer.wait()
        if time.monotonic() - start < window:
            passed_in_first_window += 1
    assert passed_in_first_window <= budget


def test_pacer_refills_after_window_elapses():
    """윈도우가 지나면 예산이 다시 차서 전부 통과한다(영구 봉쇄가 아니다)."""
    pacer = _Pacer(per_minute=1, window_sec=0.01)
    for _ in range(4):
        pacer.wait()            # 소진→대기→리필을 반복해도 데드락 없이 끝난다


def test_pacer_budget_holds_under_concurrent_callers():
    """동시 호출에서도 윈도우 예산을 넘기지 않는다 — 락 밖 sleep이 카운트를 새게 하면 여기서 깨진다."""
    budget, window = 3, 0.2
    pacer = _Pacer(per_minute=budget, window_sec=window)
    start = time.monotonic()
    lock, passed = threading.Lock(), []

    def worker():
        pacer.wait()
        if time.monotonic() - start < window:
            with lock:
                passed.append(1)

    threads = [threading.Thread(target=worker) for _ in range(budget * 4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(passed) <= budget


def test_pacer_disabled_when_per_minute_is_zero():
    """per_minute=0은 제한 해제 — 무한 대기하지 않는다."""
    pacer = _Pacer(per_minute=0)
    for _ in range(5):
        pacer.wait()
