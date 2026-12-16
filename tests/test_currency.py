# Copyright (c) 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import pytest

from owe import Currency, Record


def test_currency_metadata() -> None:
  """Keep names, non-ASCII characters, and numeric code padding from SIX."""
  assert Currency("SGD").name == "Singapore Dollar"
  assert Currency("TOP").name == "Pa\u2019anga"
  assert Currency("ALL").numeric_code == "008"


@pytest.mark.parametrize(
  ("code", "exponent", "amount", "minor_units"),
  [
    ("JPY", 0, "1234", 1234),
    ("USD", 2, "0.29", 29),
    ("SGD", 2, "12.30", 1230),
    ("IQD", 3, "1.234", 1234),
    ("KWD", 3, "0.001", 1),
    ("KWD", 3, "9223372036854775.807", 2**63 - 1),
    ("CLF", 4, "0.1234", 1234),
    ("UYW", 4, "900719925474.0993", 2**53 + 1),
  ],
)
def test_currency_amounts(
  code: str, exponent: int, amount: str, minor_units: int
) -> None:
  """Round-trip amounts exactly at the ISO precision, including large values."""
  currency = Currency(code)
  assert currency.exponent == exponent
  assert currency.parse_amount(amount) == minor_units
  assert currency.format_amount(minor_units) == amount


@pytest.mark.parametrize(
  ("code", "amount"),
  [
    ("JPY", "0.1"),
    ("JPY", "9223372036854775808"),
    ("USD", "0.291"),
    ("USD", "1.00000000000000000000000000001"),
    ("KWD", "1.2345"),
    ("CLF", "0.00001"),
    ("SGD", "0"),
    ("SGD", "-1"),
    ("SGD", "NaN"),
    ("SGD", "Infinity"),
    ("SGD", "invalid"),
  ],
)
def test_invalid_amounts(code: str, amount: str) -> None:
  """Reject out-of-range amounts and fractional minor units without rounding."""
  with pytest.raises(ValueError, match=f"Invalid {code} amount"):
    Currency(code).parse_amount(amount)


def test_record_csv_uses_minor_units() -> None:
  """Round-trip large integer amounts exactly without currency conversion."""
  amount = 2**53 + 1
  row = ["1", "DEBT", "a", "b", str(amount), "a", "2026-01-01", "", "1"]
  record = Record.from_csv_row(row)
  assert record.amount == amount
  assert record.to_csv_row()[4] == amount


@pytest.mark.parametrize("amount", ["1.23", "0", "-1"])
def test_invalid_record_csv_amount(amount: str) -> None:
  """Require CSV amounts to be positive integers."""
  row = ["1", "DEBT", "a", "b", amount, "a", "2026-01-01", "", "1"]
  with pytest.raises(ValueError, match="positive integer amount"):
    Record.from_csv_row(row)
