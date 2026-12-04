"""One-step demand forecasts with a single ridge regression."""
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIELDS = ("actual", "temperature", "cloud", "radiation", "wind")


def features(last, hour, target_program):
    angle = 2 * math.pi * hour / 24
    return [1, (last["actual"] / last["program"] - 1) * 10,
            (last["temperature"] - 23) / 8, (last["cloud"] - 50) / 40,
            last["radiation"] / 800, last["wind"] / 6,
            math.sin(angle), math.cos(angle), target_program / last["program"] - 1]


def predict(weights, last, program, cut):
    values = []
    for offset, coeffs in enumerate(weights[:24-cut]):
        h = cut + offset
        x = features(last, h, program[h])
        correction = sum(a*b for a,b in zip(coeffs, x))
        values.append(round(max(0, program[h]*(1+correction)), 1))
    return values


def breach(actual, program):
    # Use decimal input semantics at the exact 5 percent boundary.
    from decimal import Decimal
    a, p = Decimal(str(actual)), Decimal(str(program))
    return abs(a - p) * 100 > p * 5


def load_weights(root=ROOT):
    return json.loads((root / "weights.json").read_text())

