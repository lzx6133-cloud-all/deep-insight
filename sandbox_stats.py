"""Fixed computation executed inside a disposable Python container."""
import json
import sys
from decimal import Decimal
from collections import defaultdict


def calculate(rows, operation):
    groups = defaultdict(list)
    for label, value in rows:
        number = Decimal(value)
        if not number.is_finite() or abs(number)>Decimal("1e15"):
            raise ValueError("invalid number")
        groups[label].append(number)
    totals = []
    for label, group in groups.items():
        value = sum(group)
        if operation == "mean":
            value /= len(group)
        totals.append([label, float(round(value,6))])
    return dict(values=totals, count=len(rows), operation=operation)


if __name__ == "__main__":
    print(json.dumps(calculate(**json.load(sys.stdin))))
