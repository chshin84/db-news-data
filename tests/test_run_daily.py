"""run_daily 오케스트레이션 — 단계 격리와 종료 코드. 스케줄러가 매일 여기에 의존하고 rc가 유일한 신호다.

단계 격리는 "뉴스 pull이 죽어도 FMP는 받는다"는 안전장치라 이 레포의 목적과 직결된다. 실제 수집은
부르지 않고 STEPS를 대체해 오케스트레이션 로직만 본다(네트워크·DB 불요).
"""
from dbnews.entrypoints import run_daily


def _run_with(monkeypatch, behaviors: dict):
    """STEPS를 대체해 main을 돌리고 (rc, 실제로 호출된 단계 순서)를 돌려준다.
    behaviors = {단계이름: 반환값 또는 던질 예외}."""
    called = []

    def make(name, behavior):
        def fn(argv):
            called.append(name)
            if isinstance(behavior, Exception):
                raise behavior
            return behavior
        return fn

    monkeypatch.setattr(run_daily, "STEPS", [(n, make(n, b)) for n, b in behaviors.items()])
    return run_daily.main([]), called


def test_real_steps_are_declared_in_order():
    """STEPS가 단계 목록의 SSOT다 — 이름은 다른 문서가 가리키는 대상이라 비어 있으면 안 된다."""
    names = [n for n, _ in run_daily.STEPS]
    assert names and len(set(names)) == len(names)      # 비지 않고 중복 없음
    assert all(callable(fn) for _, fn in run_daily.STEPS)


def test_all_steps_succeed_returns_zero(monkeypatch):
    rc, called = _run_with(monkeypatch, {"a": 0, "b": 0, "c": 0})
    assert rc == 0
    assert called == ["a", "b", "c"]                    # 선언 순서대로 전부 실행


def test_step_exception_does_not_block_later_steps(monkeypatch):
    """앞 단계가 터져도 뒤 단계는 모두 돈다(격리). 그리고 rc가 실패를 알린다."""
    rc, called = _run_with(monkeypatch, {"a": RuntimeError("boom"), "b": 0, "c": 0})
    assert called == ["a", "b", "c"]
    assert rc != 0


def test_nonzero_step_return_propagates_to_rc(monkeypatch):
    """단계가 비0을 반환해도 실패로 잡는다(예외만 세는 것이 아니다)."""
    rc, called = _run_with(monkeypatch, {"a": 0, "b": 3, "c": 0})
    assert called == ["a", "b", "c"]
    assert rc != 0


def test_last_step_failure_still_fails_loud(monkeypatch):
    """마지막 단계가 실패해도 rc가 0으로 덮이지 않는다."""
    rc, _ = _run_with(monkeypatch, {"a": 0, "b": 0, "c": RuntimeError("late")})
    assert rc != 0
