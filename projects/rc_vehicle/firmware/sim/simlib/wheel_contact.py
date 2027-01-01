"""Продольный контакт одной эквивалентной группы ведущих колёс (LOS-583)."""


def solve_contact(*, dt: float, mass: float, radius: float, inertia: float,
                  u: float, v: float, q: float, torque: float, damping: float,
                  force_min: float, force_max: float) -> tuple[float, float, float]:
    """Вернуть u1, v1 [м/с] и среднюю силу дороги на кузов [Н].

    torque [Н·м] задан на колёсах до линейных потерь damping·u1 [Н].
    q [м/с²] — ускорение кузова без контакта. При положительных J, R, m
    и dt достаточно одной проекции импульса на допустимый интервал.
    """
    if dt == 0:
        return u, v, 0.0

    # M·(u1−u) = dt·(T/R − D·u1) − P. Сопротивление неявное:
    # при малой J коэффициент затухания M/(M+dt·D) остаётся в [0,1].
    rotating_mass = inertia / radius / radius
    effective = rotating_mass + dt * damping
    free_body = v + dt * q
    drive = torque / radius
    # Подставляем u1 = v1 = free_body + P/m. Разность скоростей берём
    # до деления на M, не вычисляя огромную свободную скорость при J → 0.
    stick = (rotating_mass * (u - free_body)
             + dt * (drive - damping * free_body)) / (1 + effective / mass)
    impulse = max(dt * force_min, min(stick, dt * force_max))
    body = free_body + impulse / mass
    if impulse == stick:
        wheel = body
    else:
        wheel = (rotating_mass * u + (dt * drive - impulse)) / effective
    return wheel, body, impulse / dt
