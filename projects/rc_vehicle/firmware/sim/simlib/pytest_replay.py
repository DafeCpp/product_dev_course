"""Opt-in pytest recorder for VehicleModel runs. No firmware changes required."""

import json
import math
from dataclasses import dataclass, field
from functools import wraps
from importlib.resources import files
from pathlib import Path

import pytest

from .four_wheel import Contact
from .vehicle_model import FourWheelOutput, StepOutput, VehicleModel

# Contact fields after the six force/geometry values are angular speed,
# signed slip, accumulated phase, radius, remaining grip (N), fraction and limit (N).
type WheelSample = list[float | None]


def grip_limit(c: Contact) -> float | None:
    """Match the contact solver, including unloaded wheels and uncapped tires."""
    limit = c.mu * c.normal if c.normal > 0 else 0.
    return limit if math.isfinite(limit) else None


def grip_margin(c: Contact) -> tuple[float | None, float | None]:
    """Radial headroom in the friction circle after both force components."""
    limit = grip_limit(c)
    if limit is None:
        return None, None
    if limit == 0:
        return 0., 0.
    margin = max(0., limit - math.hypot(c.fx, c.fy))
    return margin, margin / limit


# First 12 fields retain the chassis layout. Optional field 12 maps wheel
# names to x, y, steering angle, wheel-local Fx, Fy and normal load.
type Frame = list[float | dict[str, WheelSample]]


@dataclass
class Track:
    elapsed: float = 0.0
    frames: list[Frame] = field(default_factory=list)
    phases: dict[str, float] = field(default_factory=dict)
    stride: int = 1
    count: int = 0
    last: Frame = field(default_factory=list)

    def record(self, car: VehicleModel, dt: float, out: StepOutput) -> None:
        self.elapsed += dt
        s, p = car.state, car.p
        self.last = [self.elapsed, s.x, s.y, s.psi, out.delta_rad, s.v, s.vy,
                     p.mass * out.long_accel, p.mass * out.lat_accel,
                     out.slip_ratio, p.com_a, p.com_b]
        if isinstance(out, FourWheelOutput) and out.contacts:
            wheels: dict[str, WheelSample] = {}
            for c in out.contacts:
                name = c.patch.name
                # Integrate every solver output before any frame decimation.
                phase = (self.phases.get(name, 0.) + dt * c.omega) % math.tau
                self.phases[name] = phase
                radius = p.wheel_radius_m * (p.front_radius_scale if name.startswith("F") else 1.)
                wheels[name] = [
                    c.patch.x, c.patch.y, c.patch.delta, c.fx, c.fy, c.normal,
                    c.omega, c.kappa, phase, radius, *grip_margin(c), grip_limit(c),
                ]
            self.last.append(wheels)
        if self.count % self.stride == 0:
            self.frames.append(self.last)
            if len(self.frames) >= 8000:
                self.frames = self.frames[::2]
                self.stride *= 2
        self.count += 1

    def export(self) -> list[Frame]:
        if self.frames[-1] is self.last:
            return self.frames
        return [*self.frames, self.last]


_runs = pytest.StashKey[list[dict]]()
_tracks = pytest.StashKey[dict[VehicleModel, Track]]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--force-replay", type=Path, help="Write RC test runs to HTML")


def pytest_configure(config: pytest.Config) -> None:
    path = config.getoption("force_replay")
    if path:
        if path.suffix.lower() != ".html" or config.getoption("numprocesses", 0):
            raise pytest.UsageError("--force-replay requires .html and serial pytest")
        config.stash[_runs] = []


@pytest.fixture(autouse=True)
def record_motion(request: pytest.FixtureRequest):
    if _runs not in request.config.stash:
        yield
        return
    tracks: dict[VehicleModel, Track] = {}
    request.node.stash[_tracks] = tracks
    step = VehicleModel.step

    @wraps(step)
    def capture(self: VehicleModel, dt: float, throttle: float, steering: float) -> StepOutput:
        result = step(self, dt, throttle, steering)
        if self not in tracks:
            tracks[self] = Track()
        tracks[self].record(self, dt, result)
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(VehicleModel, "step", capture)
        yield


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    report = yield
    if report.when == "call" and _tracks in item.stash:
        for i, track in enumerate(item.stash[_tracks].values(), 1):
            item.config.stash[_runs].append({
                "name": item.nodeid, "car": i, "status": report.outcome,
                "frames": track.export(),
            })
        del item.stash[_tracks]
    return report


def render(runs: list[dict]) -> str:
    template = files("simlib").joinpath("force_replay.html").read_text(encoding="utf-8")
    payload = json.dumps(runs, allow_nan=False, separators=(",", ":"))
    return template.replace("/*RUNS*/", payload.replace("<", r"\u003c"))


def pytest_sessionfinish(session: pytest.Session) -> None:
    if _runs in session.config.stash:
        path = session.config.getoption("force_replay")
        path.write_text(render(session.config.stash[_runs]), encoding="utf-8")
