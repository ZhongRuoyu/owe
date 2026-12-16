# Copyright (c) 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

import pytest

from scripts.update_currency import generate_module


def currency_list(*entries: tuple[str, str, str, str]) -> bytes:
  """Build a small List One document for offline generator tests."""
  rows = "".join(
    f"<CcyNtry><Ccy>{code}</Ccy><CcyNm>{name}</CcyNm><CcyNbr>{number}</CcyNbr>"
    f"<CcyMnrUnts>{digits}</CcyMnrUnts></CcyNtry>"
    for code, name, number, digits in entries
  )
  return (
    '<ISO_4217 Pblshd="2026-01-01"><CcyTbl><CcyNtry/>'
    f"{rows}</CcyTbl></ISO_4217>"
  ).encode()


def test_generate_currency_table() -> None:
  """Deduplicate, sort, and exclude codes without a numeric exponent."""
  usd = ("USD", "US Dollar", "840", "2")
  xml = currency_list(
    usd, ("XAU", "Gold", "959", "N.A."), ("JPY", "Yen ", "392", "0"), usd
  )
  module, count = generate_module(xml)
  expected_count = 2
  assert count == expected_count
  assert "2026-01-01" in module
  assert module.endswith(
    "CURRENCIES = {\n"
    '  "JPY": CurrencyInfo("Yen", "392", 0),\n'
    '  "USD": CurrencyInfo("US Dollar", "840", 2),\n'
    "}\n"
  )


@pytest.mark.parametrize(
  ("xml", "message"),
  [
    (currency_list(), "No currencies"),
    (
      currency_list(("JPY", "Yen", "392", "0"), ("JPY", "Yen", "392", "2")),
      "Conflicting currency data",
    ),
    (currency_list(("JPY", "Yen", "392", "unknown")), "Invalid currency entry"),
    (currency_list(("JP", "Yen", "392", "0")), "Invalid currency entry"),
    (currency_list(("JPY", "", "392", "0")), "Invalid currency entry"),
    (currency_list(("JPY", "Yen", "39", "0")), "Invalid currency entry"),
  ],
)
def test_invalid_currency_list(xml: bytes, message: str) -> None:
  """Fail before writing an empty, conflicting, or malformed table."""
  with pytest.raises(ValueError, match=message):
    generate_module(xml)
