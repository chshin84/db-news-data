"""load_factors_config — 팩터 설정 로더의 fail-loud 계약과 실제 config/factors.yaml 접지.

유니버스 키가 조용히 기본값으로 넘어가면 수집 대상 자체가 바뀌므로(screener 1,000종목 ↔ constituent
~600종목) 무음 폴백이 없어야 한다. 값의 집은 config 한 곳이다(코드 기본값 없음).
"""
from pathlib import Path

import pytest

from dbnews.entrypoints.run_factors import load_factors_config

REPO = Path(__file__).resolve().parents[1]
REAL = str(REPO / "config" / "factors.yaml")


def test_real_factors_yaml_loads_with_all_required_keys():
    """실제 운영 설정이 로더를 통과한다 — 필수 키를 늘린 변경이 운영을 깨뜨리지 않았다는 증거."""
    cfg = load_factors_config(REAL)
    assert cfg["universe"] in ("screener", "constituent")
    assert isinstance(cfg["screener_limit"], int) and cfg["screener_limit"] > 0
    assert isinstance(cfg["max_symbols"], int) and cfg["max_symbols"] >= 0


def _write(tmp_path, body: str) -> str:
    p = tmp_path / "factors.yaml"
    p.write_text(body, encoding="utf-8")
    return str(p)


BASE = "universe: screener\nscreener_limit: 10\nmax_symbols: 0\n"


def test_missing_universe_fails_loud_instead_of_defaulting(tmp_path):
    path = _write(tmp_path, "screener_limit: 10\nmax_symbols: 0\n")
    with pytest.raises(ValueError, match="universe"):
        load_factors_config(path)


def test_unknown_universe_fails_loud(tmp_path):
    path = _write(tmp_path, "universe: russell\nscreener_limit: 10\nmax_symbols: 0\n")
    with pytest.raises(ValueError, match="universe"):
        load_factors_config(path)


def test_missing_screener_limit_fails_loud(tmp_path):
    path = _write(tmp_path, "universe: screener\nmax_symbols: 0\n")
    with pytest.raises(ValueError, match="screener_limit"):
        load_factors_config(path)


def test_missing_max_symbols_fails_loud(tmp_path):
    path = _write(tmp_path, "universe: screener\nscreener_limit: 10\n")
    with pytest.raises(ValueError, match="max_symbols"):
        load_factors_config(path)


def test_constituent_requires_known_indices(tmp_path):
    path = _write(tmp_path, "universe: constituent\nindices: [russell2000]\n"
                            "screener_limit: 10\nmax_symbols: 0\n")
    with pytest.raises(ValueError, match="인덱스"):
        load_factors_config(path)


def test_constituent_requires_nonempty_indices(tmp_path):
    path = _write(tmp_path, "universe: constituent\nscreener_limit: 10\nmax_symbols: 0\n")
    with pytest.raises(ValueError, match="indices"):
        load_factors_config(path)


def test_bad_screener_limit_fails_loud(tmp_path):
    path = _write(tmp_path, "universe: screener\nscreener_limit: 0\nmax_symbols: 0\n")
    with pytest.raises(ValueError, match="screener_limit"):
        load_factors_config(path)


def test_valid_config_round_trips(tmp_path):
    cfg = load_factors_config(_write(tmp_path, BASE))
    assert cfg == {"universe": "screener", "indices": [], "screener_limit": 10, "max_symbols": 0}
