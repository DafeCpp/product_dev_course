"""LOS-586. Сравнение на совпадающих метках времени без интерполяции."""

import numpy as np
import pytest

from simlib.convergence import CASES, RATES, REFERENCE, errors, events, simulate

# Верхние границы максимальных отклонений при 500 Гц. Масштабирование по
# разности шагов и исключение для срыва в кинематику описаны в reports/los-586.md.
# (м, м/с, рад/с, м/с²)
LIMITS = {
    ("snake", 0.0): (0.015, 0.007, 0.055, 0.125),
    ("snake", 0.7): (0.080, 0.13, 3.3, 6.5),
    ("slow", 0.0): (0.017, 0.0055, 0.005, 0.030),
    ("slow", 0.7): (0.018, 0.0055, 0.060, 0.45),
    ("spin", 0.0): (0.014, 0.014, 0, 0),
    ("spin", 0.7): (0.011, 0.012, 0, 0),
}


def test_common_endpoints():
    ref = np.zeros((4, 7))
    ref[::2] = 100  # несовпадающие моменты
    ref[1, :5] = [3, -4, 0, 2, -4]
    ref[3, :5] = [0, 0, -3, -1, 0]
    assert errors(np.zeros((2, 7)), ref) == pytest.approx([5, 3, 2, 4, 1.5, 2])


@pytest.mark.parametrize("case,mu", CASES)
def test_convergence(case, mu):
    ref = simulate(case, mu, REFERENCE)
    assert np.isfinite(ref).all()
    expected = events(ref, REFERENCE)
    assert {"kin_up_1", "mark_up_1", "dyn_up_1", "dyn_down_1"} <= expected.keys()
    if case == "slow":
        assert expected["dyn_down_1"] < expected["mark_down_1"] < expected["kin_down_1"]
        assert ref[-1, 2] < 0
    if case == "spin" and mu:
        assert 0.2 < expected["slip_1"] < 0.6 < expected["slip_2"] < 0.7
    drift = case == "snake" and mu > 0
    previous = None
    for hz in RATES:
        rows = simulate(case, mu, hz)
        assert np.isfinite(rows).all()
        assert len(rows) * (REFERENCE // hz) == len(ref)
        actual = events(rows, hz)
        assert actual.keys() == expected.keys()
        for key, t in expected.items():
            ticks = 7 if drift and "_down_" in key else 1
            assert abs(actual[key]-t) <= ticks/hz, (hz, key, actual[key], t)
        if case == "spin" and mu:
            assert rows[:, 6].max() > 0.19
            assert np.all(rows[hz:, 6] == 0)
        if case == "snake":
            assert rows[:, 3].max() > 1 and rows[:, 3].min() < -1
            if drift:
                assert np.degrees(abs(rows[:, 5]).max()) > 70
                assert rows[-1, 3] == 0

        scale = (1/hz - 1/REFERENCE) / (1/500 - 1/REFERENCE)
        limits = np.array(LIMITS[case, mu])
        diff = errors(rows, ref)
        if drift:
            # При разном времени выхода в кинематику проверяем и полные
            # максимумы, и сходимость средних ошибок без удаления отсчётов.
            assert np.all(diff[2:4] <= limits[2:]), (hz, diff)
            metrics = diff[[0, 1, 4, 5]]
            limits[2:] = [0.045, 0.090]
        else:
            metrics = diff[:4]
        assert np.all(metrics <= limits*scale), (hz, metrics, limits*scale)
        if previous is not None:
            assert np.all(metrics <= 0.7*previous), (hz, metrics, previous)
        previous = metrics


def test_snake_regime_timing():
    # Абсолютные ориентиры защищают от одновременного сдвига всех сеток.
    rows = simulate("snake", 0.7, 16_000)
    assert len(rows) == 48_000
    times = events(rows, 16_000)
    assert times == pytest.approx({
        "kin_up_1": 0.1264375, "mark_up_1": 0.1608125, "dyn_up_1": 0.22125,
        "dyn_down_1": 2.469625, "mark_down_1": 2.4933125, "kin_down_1": 2.505875,
    }, abs=0.000125)
