"""Deterministic simulated observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    angle = 2 * np.pi * (i // 2) / 90.0 + rng.normal(0, 0.018)
    radius = ((0.43, 1.22)[i % 2]) + rng.normal(0, 0.042)
    if i in (37, 61, 118, 142):
        radius = rng.uniform(0.72, 0.85)
    return {"lead_cp": radius * np.cos(angle), "trail_cp": radius * np.sin(angle),
            "incidence_deg": 12.0 * np.sin(angle - 0.25) + rng.normal(0, 0.45)}


def sample_rows():
    rng = np.random.default_rng(566)
    rows = []
    for i in range(180):
        observation_data = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value
                  for key, value in observation_data.items()}
        rows.append({"id": f"wind-vane--{i + 1:03d}", **values})
    return rows
