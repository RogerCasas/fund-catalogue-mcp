"""
ISIN check digit.

An ISIN is 2 letters + 9 letters or digits + 1 check digit. A language model that half-remembers
an ISIN usually produces one whose check digit is wrong, so checking it turns "fund not found"
into the more useful "that is not a real ISIN: search by name instead".
"""

import re

ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


# GOAL:   compute the check digit of the first 11 characters.
# HOW:    letters become numbers (A=10 … Z=35), then the Luhn rule: from the right, double every
#         second digit starting with the last one, add up all digits, and complete to a ten.
# RESULT: 0–9.
def check_digit(body: str) -> int:
    digits = "".join(str(int(ch, 36)) for ch in body)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 == 0 else 1)
        total += n // 10 + n % 10
    return (10 - total % 10) % 10


def is_valid(isin: str) -> bool:
    return bool(ISIN_RE.fullmatch(isin)) and check_digit(isin[:11]) == int(isin[11])
