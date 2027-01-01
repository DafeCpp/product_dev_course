"""Six seconds of alternating steering and throttle for the pytest replay."""

import math

from simlib import VehicleModel, get_profile


def test_slalom():
    car = VehicleModel(get_profile("four_wheel"), dynamic=True)
    for i in range(1200):
        t = i * .005
        throttle = .42 + .48 * math.cos(2 * math.pi * t / 1.8)
        steering = .65 * math.sin(2 * math.pi * t / 2.4)
        out = car.step(.005, throttle, steering)
        assert len(out.contacts) == 4
        assert all(math.isfinite(c.fx) and math.isfinite(c.fy) for c in out.contacts)
