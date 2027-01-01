"""LOS-588. Измерение на границе шага физики, доставка и чтение по разным часам."""

import heapq
import random
from dataclasses import dataclass

from .frame import SensorFrame
from .sensors import RoadNoiseModel, imu_accel, sample_sensors, suspended_accel
from .vehicle_model import StepOutput, VehicleModel


@dataclass(frozen=True)
class ImuTiming:
    period_us: int = 2000
    delay_us: int = 0
    jitter_us: int = 0
    seed: int = 0
    average_accel: bool = True

    def __post_init__(self):
        for name in ("period_us", "delay_us", "jitter_us", "seed"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} должен быть неотрицательным целым числом")
        if not self.period_us:
            raise ValueError("period_us должен быть положительным")
        if type(self.average_accel) is not bool:
            raise ValueError("average_accel должен быть bool")


@dataclass(frozen=True)
class ImuRead:
    """Отсчёт, переданный в sim_host. До первой доставки обе метки равны None."""

    read_us: int
    measured_us: int | None
    available_us: int | None
    fresh: bool
    samples_taken: int


class ImuSampler:
    def __init__(self, timing: ImuTiming, model: VehicleModel, noise: RoadNoiseModel | None):
        self.timing = timing
        self.model = model
        self.noise = noise
        self._rng = random.Random(timing.seed)
        self._pending: list[tuple[int, int, SensorFrame]] = []
        self._held: SensorFrame | None = None
        self._measured = self._available = None
        self._time = self._last = self._count = 0
        self._next = timing.period_us
        self._sum_x = self._sum_y = self._sum_z = 0.0
        self.last_read: ImuRead | None = None

    def _sample(self, out, elapsed, accel=None):
        m = self.model
        return sample_sensors(out, m.state.psi, m.p, elapsed / 1000, self.noise,
                              m.slope_rad, m.bank_rad, accel=accel)

    def _enqueue(self, frame):
        t = self.timing
        jitter = self._rng.randint(-t.jitter_us, t.jitter_us) if t.jitter_us else 0
        ready = self._time + max(0, t.delay_us + jitter)
        heapq.heappush(self._pending, (ready, self._time, frame))
        self._count += 1

    def read(self, initial: StepOutput) -> SensorFrame:
        if self._held is None:
            # До первой доставки в протоколе нет признака отсутствия IMU.
            m = self.model
            rest = m.initial_output()
            self._held = sample_sensors(rest, m.state.psi, m.p, 0, None,
                                        m.slope_rad, m.bank_rad)
            self._enqueue(self._sample(initial, self.timing.period_us))
        fresh = False
        while self._pending and self._pending[0][0] <= self._time:
            ready, measured, sample = heapq.heappop(self._pending)
            # При большом джиттере старый пакет может прийти позже нового.
            if self._measured is None or measured > self._measured:
                self._held = sample
                self._measured, self._available = measured, ready
                fresh = True
        self.last_read = ImuRead(self._time, self._measured, self._available, fresh, self._count)
        return self._held

    def advance(self, step_us: int, out: StepOutput) -> None:
        """После завершённого подшага. Период датчика не короче шага физики."""
        self._time += step_us
        if self.timing.average_accel:
            m = self.model
            if m.p.suspension:
                x, y, z = suspended_accel(out, m.p, m.slope_rad, m.bank_rad)
                self._sum_z += step_us*z
            else:
                x, y = imu_accel(out, m.p)
            self._sum_x += step_us*x
            self._sum_y += step_us*y
        if self._time < self._next:
            return
        elapsed = self._time - self._last
        accel = None
        if self.timing.average_accel:
            accel = (self._sum_x/elapsed, self._sum_y/elapsed)
            if self.model.p.suspension:
                accel += (self._sum_z/elapsed,)
        self._enqueue(self._sample(out, elapsed, accel))
        self._sum_x = self._sum_y = self._sum_z = 0.0
        self._last = self._time
        # Сдвигаем идеальный срок, чтобы округление к сетке физики не накапливалось.
        self._next += self.timing.period_us
