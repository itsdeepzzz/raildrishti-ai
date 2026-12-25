from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Case:
    name: str
    rain: float | None
    moisture: float | None
    tilt: float | None
    drain: float | None


def evaluate_case(c: Case) -> dict:
    if c.moisture is None or c.tilt is None:
        return {"case": c.name, "status": "SENSOR_FAULT", "risk_score": None}

    rain = max(0.0, c.rain or 0.0)
    moist = max(0.0, min(100.0, c.moisture))
    tilt = abs(c.tilt)
    drain = max(0.0, min(100.0, c.drain if c.drain is not None else 85.0))

    corroborated = (tilt >= 1.2 and moist >= 75.0) or (tilt >= 2.0) or (moist >= 90.0 and drain < 45.0)
    raw = (
        0.34 * min(1.0, tilt / 2.2)
        + 0.26 * max(0.0, (moist - 65.0) / 35.0)
        + 0.18 * max(0.0, (70.0 - drain) / 70.0)
        + 0.12 * min(1.0, rain / 110.0)
    )
    score = int(max(4, min(99, round(raw * 100))))
    if not corroborated and score >= 75:
        score = 68

    status = "CRITICAL_WATCH" if score >= 38 else "NORMAL_RAIN"
    return {"case": c.name, "status": status, "risk_score": score, "corroborated": corroborated}


def main() -> None:
    cases = [
        Case("cloudburst_only", 110.0, 55.0, 0.2, 92.0),
        Case("wire_cut_fault", 35.0, None, None, 75.0),
        Case("creep_plus_saturation", 48.0, 88.0, 1.9, 40.0),
        Case("normal_monsoon", 18.0, 50.0, 0.3, 88.0),
    ]
    for case in cases:
        print(evaluate_case(case))


if __name__ == "__main__":
    main()