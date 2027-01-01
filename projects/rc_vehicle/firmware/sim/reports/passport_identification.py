"""LOS-594. Контроль идентификации Rbat и наблюдаемости G/R."""

import argparse
import hashlib
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from simlib.passport_run import scores
from simlib.ride_validation import read_los213


def identify():
    # Независимые синтетические поездки, одинаковые температура и заряд.
    train = np.array([0, 1, 3, 2, 4, 0], float)
    validation = np.array([0, 2, 5, 3, 1, 0], float)
    voc = 11.8
    truth = 0.073
    train_v = voc - truth * train
    test_v = voc - truth * validation
    estimates = [
        least_squares(
            lambda x: voc - x[0] * train - train_v,
            [x0],
            bounds=(0.001, 0.25),
            gtol=1e-13,
        ).x[0]
        for x0 in (0.01, 0.05, 0.22)
    ]

    def evaluate(r):
        return scores(voc - r * validation, test_v, np.arange(len(validation)))

    # При качении без скольжения omega_motor = v G/R.
    speed = np.array([0.2, 0.7, 1.3, 1.9])
    gear, radius = 12, 0.032
    jacobian = np.column_stack((speed / radius, -speed * gear / radius**2))
    return {
        "estimates": estimates,
        "before": evaluate(0.05),
        "after": evaluate(estimates[0]),
        "rank": int(np.linalg.matrix_rank(jacobian)),
        "ratio": gear / radius,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("los32", type=Path, nargs="?")
    folder = parser.parse_args().los32
    print(identify())
    if folder:
        from reports.ride_validation import RIDES

        for name, expected in RIDES.items():
            path = folder / f"telemetry_log_{name}.csv"
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError(f"Контрольная сумма {path}")
            ride = read_los213(path)
            print(
                name,
                len(ride.time_ms),
                ride.time_ms[-1],
                "ms — исключён, сборка неизвестна",
            )
