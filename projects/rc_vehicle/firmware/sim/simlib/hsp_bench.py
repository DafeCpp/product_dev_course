"""LOS-595. Shared E1 bench maneuvers for tests and report generation."""

from dataclasses import replace

from .profiles import get_profile
from .vehicle_model import VehicleModel


def maneuver(case, road=False, dt=0.002):
    """Identical steering, rotor torque and initial conditions across tires."""
    p = get_profile("hsp_94123_bench")
    m = VehicleModel(replace(p, tire_mu=0.9) if road else p, True)
    if case in ("circle", "recovery"):
        m.state.v = 2.0
        m.state.omega = (2 / p.wheel_radius_m,) * 4
        if case == "recovery":
            m.state.vy, m.state.r = -0.5, 0.7
    for i in range(round(1.6 / dt)):
        t = i * dt
        if case == "circle":
            torque, steer = 0.004, 0.32
        elif case == "recovery":
            torque, steer = (0.003, -0.12) if t < 0.18 else (0.003, 0)
        elif case == "cycle":
            torque, steer = (0.02 if t < 0.45 else 0 if t < 0.65 else -0.02), 0
        elif case == "smooth":
            torque, steer = 0.015 * min(1, t / 0.3), 0
        else:
            raise ValueError(case)
        o = m.step_torque(dt, torque, steer)
        yield m, o
