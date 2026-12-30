"""Dice roller. Other scripts (such as the lead resolver) call this instead of rolling themselves.

Library use:
    from dice import roll_d20
    value = roll_d20()            # 1..20

Command line:
    python in-game/dice.py --sides 20 --count 1
"""

from __future__ import annotations

import argparse
import json
import random


_RNG = random.SystemRandom()


def roll_dice(count: int = 1, sides: int = 20) -> list[int]:
    """Roll `count` dice with `sides` faces each; returns the individual results."""
    if not isinstance(count, int) or count < 1 or count > 100:
        raise ValueError("count must be an integer from 1 to 100")
    if not isinstance(sides, int) or sides < 2 or sides > 1000:
        raise ValueError("sides must be an integer from 2 to 1000")
    return [_RNG.randint(1, sides) for _ in range(count)]


def roll_d20() -> int:
    return roll_dice(1, 20)[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="Roll dice")
    parser.add_argument("--sides", type=int, default=20)
    parser.add_argument("--count", type=int, default=1)
    args = parser.parse_args()
    results = roll_dice(args.count, args.sides)
    print(json.dumps({"sides": args.sides, "results": results, "total": sum(results)}, indent=2))


if __name__ == "__main__":
    main()
