# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from dataclasses import dataclass
from decimal import Decimal, DecimalException, Inexact, localcontext

from ._currency import CURRENCIES

# Both ledger backends store amounts as signed 64-bit integers.
MAX_MINOR_UNITS = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class Currency:
  """An ISO 4217 currency with a defined minor unit exponent."""

  code: str
  exponent: int

  def __init__(self, code: str, *, exponent: int | None = None) -> None:
    """Use stored precision when supplied, otherwise use the ISO exponent."""
    if code not in CURRENCIES:
      msg = f"Unsupported currency code: {code!r}"
      raise ValueError(msg)
    if exponent is None:
      exponent = CURRENCIES[code].exponent
    elif not isinstance(exponent, int) or exponent < 0:
      msg = f"Invalid currency exponent: {exponent!r}"
      raise ValueError(msg)
    object.__setattr__(self, "code", code)
    object.__setattr__(self, "exponent", exponent)

  @property
  def name(self) -> str:
    """Return the currency's English name from ISO 4217."""
    return CURRENCIES[self.code].name

  @property
  def numeric_code(self) -> str:
    """Return the three-digit ISO 4217 code, including leading zeros."""
    return CURRENCIES[self.code].numeric_code

  @property
  def minor_units_per_unit(self) -> int:
    """Return the number of minor units in one major unit."""
    return 10**self.exponent

  def parse_amount(self, amount: str) -> int:
    """Convert a positive amount to signed 64-bit minor units exactly."""
    try:
      # Reject even a fractional digit beyond the decimal context's precision.
      with localcontext() as context:
        context.traps[Inexact] = True
        units = Decimal(amount) * self.minor_units_per_unit
        if units.is_finite() and units > 0:
          if units > MAX_MINOR_UNITS:
            msg = (
              f"Invalid {self.code} amount: {amount!r}. "
              f"Maximum is {self.format_amount(MAX_MINOR_UNITS)}."
            )
            raise ValueError(msg)
          return int(units.to_integral_exact())
    except DecimalException:
      pass
    msg = (
      f"Invalid {self.code} amount: {amount!r}. "
      "Expected a positive amount with no fractional minor units."
    )
    raise ValueError(msg)

  def format_amount(self, amount: int) -> str:
    """Format integer minor units as a fixed-precision decimal string."""
    value = Decimal(amount) / self.minor_units_per_unit
    return f"{value:.{self.exponent}f}"
