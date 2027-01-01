"""LOS-587. Проверки без зависимости от внешних логов."""

import math

import numpy as np
import pytest

from simlib.profiles import get_profile
from simlib.ride_validation import Ride, metrics, read_los213, replay
from simlib.vehicle_model import VehicleModel


def write_log(tmp_path, last="111,0,0,0,0,0,0,1"):
    path = tmp_path / "ride.csv"
    path.write_text("ts_ms,throttle,steering,yaw_rate_dps,ax,ay,speed_ms,rc_throttle\n"
                    "100,0.2,-0.5,-10,-0.2,0.1,1.3,1\n" + last + "\n")
    return path


def test_los213_conventions(tmp_path):
    ride = read_los213(write_log(tmp_path))
    assert ride.time_ms.tolist() == [0, 11]
    assert ride.applied[0].tolist() == [0.2, -0.5]
    assert ride.measured[0] == pytest.approx([10, 1.96133, 0.980665, 1.3])


@pytest.mark.parametrize("last", ["100,0,0,0,0,0,0", "121,0,0,0,0,0,0",
                                  "110,0,0,nan,0,0,0", "110,,0,0,0,0,0",
                                  "110,1.1,0,0,0,0,0", "110.5,0,0,0,0,0,0"])
def test_bad_log(tmp_path, last):
    with pytest.raises(ValueError):
        read_los213(write_log(tmp_path, last))


@pytest.mark.parametrize("hz", [500, 2000])
def test_command_hold_and_alignment(hz):
    # Команда в 11 мс вступает в силу в 12, команда в 22 — в 22.
    ride = Ride(np.array([0, 11, 22, 32]), np.array([[1, 0], [0, 0.5], [-1, 0], [1, 1]]),
                np.zeros((4, 4)))
    actual = replay(ride, hz)
    expected = [[0, 0, 0, 0]]
    m = VehicleModel(get_profile("default"), dynamic=True)
    for t in range(0, 32, 2):
        gas, steer = (1, 0) if t < 12 else (0, 0.5) if t < 22 else (-1, 0)
        for _ in range(hz//500):
            out = m.step(1/hz, gas, steer)
        if t+2 in (10, 22, 32):
            expected.append([math.degrees(out.yaw_rate), out.long_accel, out.lat_accel,
                             math.hypot(out.speed, m.state.vy)])
    np.testing.assert_array_equal(actual, expected)
    delayed = replay(ride, hz, delay_ms=10)
    assert not delayed[:2].any()
    assert delayed[2, 1] > actual[2, 1]
    np.testing.assert_array_equal(replay(ride, hz), actual)


def test_metrics():
    pred = np.array([[3., 0.], [-4., -2.]])
    results = metrics(pred, np.zeros_like(pred))
    assert results[0] == pytest.approx((math.sqrt(12.5), 4))
    assert results[1] == pytest.approx((math.sqrt(2), 2))
