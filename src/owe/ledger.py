# Copyright (c) 2024 - 2026 Ruoyu Zhong
# SPDX-License-Identifier: MIT

from functools import cache
from logging import Logger

from .currency import Currency
from .database import Database
from .record import AggregatedRecord, Record
from .summary_transaction import SummaryTransaction
from .user import User


class Ledger:
  """Manage the users, records, and settlement summaries for one ledger."""

  _database: Database
  _currency: Currency
  _logger: Logger | None

  def __init__(
    self,
    database: Database,
    *,
    logger: Logger | None = None,
  ) -> None:
    """Open an initialized ledger using its stored currency."""
    self._database = database
    self._currency = database.get_currency()
    self._logger = logger

  @property
  def currency(self) -> Currency:
    """Return the currency and precision fixed at ledger creation."""
    return self._currency

  def get_users(self, *, active_only: bool = False) -> list[User]:
    """Return users, optionally filtered to active users."""
    return self._database.get_users(active_only=active_only)

  def add_user(self, user: User) -> None:
    """Add a user to the database."""
    self._database.add_user(user)
    if self._logger:
      self._logger.info("User %s with name %s added", user.id, user.name)

  def set_user_active(self, user_id: str, *, active: bool) -> int:
    """Set a user's active status."""
    result = self._database.set_user_active(user_id, active=active)
    if self._logger:
      status = "activated" if active else "deactivated"
      self._logger.info("User %s %s", user_id, status)
    return result

  def get_records(self, *, active_only: bool = False) -> list[Record]:
    """Return records, optionally filtered to active records."""
    return self._database.get_records(active_only=active_only)

  def get_records_by_ids(self, ids: list[int]) -> list[Record]:
    """Return records whose ID appears in ``ids``."""
    record_ids = set(ids)
    return [record for record in self.get_records() if record.id in record_ids]

  def add_records(
    self,
    record: AggregatedRecord,
    *,
    expected_balances: dict[str, int] | None = None,
  ) -> list[Record]:
    """Persist split records if any supplied net balances still match."""
    records = record.to_records()
    self._database.add_records(records, expected_balances=expected_balances)
    if self._logger:
      self._logger.info(
        "%d record(s) of type %s added by %s",
        len(records),
        record.type.value,
        record.created_by,
      )
    return records

  def set_records_active(
    self,
    ids: list[int],
    *,
    active: bool,
  ) -> list[int]:
    """Activate or cancel records and return the IDs that changed."""
    changed = self._database.set_records_active(ids, active=active)
    if self._logger:
      action = "activated" if active else "canceled"
      self._logger.info("%d record(s) %s: %s", len(changed), action, changed)
    return changed

  def get_summary(self) -> list[SummaryTransaction]:
    """Return a minimized transfer plan from current balances."""
    net_balances = self._database.get_net_balances()
    balances = [
      (user, balance) for user, balance in net_balances.items() if balance != 0
    ]
    total = sum(balance for _, balance in balances)
    if total != 0:
      msg = "Net balances must sum to zero"
      raise ValueError(msg)

    transactions: list[SummaryTransaction] = []
    for group in Ledger._zero_sum_groups(balances):
      transactions.extend(Ledger._settle_zero_sum_group(group))

    return transactions

  @staticmethod
  def _zero_sum_groups(
    balances: list[tuple[str, int]],
  ) -> list[list[tuple[str, int]]]:
    """Partition balances into the most possible zero-sum groups."""
    amounts = [amount for _, amount in balances]
    masks = Ledger._zero_sum_group_masks(amounts)
    return [
      [balances[index] for index in range(len(balances)) if mask & (1 << index)]
      for mask in masks
    ]

  @staticmethod
  def _zero_sum_group_masks(balances: list[int]) -> list[int]:
    """Return masks for an optimal zero-sum partition of balances."""
    full_mask = (1 << len(balances)) - 1
    subset_sums = [0] * (full_mask + 1)
    for mask in range(1, full_mask + 1):
      low_bit = mask & -mask
      index = low_bit.bit_length() - 1
      subset_sums[mask] = subset_sums[mask ^ low_bit] + balances[index]

    @cache
    def best_partition(mask: int) -> tuple[int, ...]:
      if mask == 0:
        return ()

      first_bit = mask & -mask
      remaining = mask ^ first_bit
      best: tuple[int, ...] = ()
      submask = remaining
      while True:
        group = submask | first_bit
        if subset_sums[group] == 0:
          candidate = (group, *best_partition(mask ^ group))
          if len(candidate) > len(best):
            best = candidate
        if submask == 0:
          break
        submask = (submask - 1) & remaining
      return best

    return list(best_partition(full_mask))

  @staticmethod
  def _settle_zero_sum_group(
    balances: list[tuple[str, int]],
  ) -> list[SummaryTransaction]:
    """Return settlement transactions for one zero-sum balance group."""
    creditors = [(user, balance) for user, balance in balances if balance > 0]
    debtors = [(user, -balance) for user, balance in balances if balance < 0]
    creditors.sort(key=lambda x: x[1], reverse=True)
    debtors.sort(key=lambda x: x[1], reverse=True)

    transactions: list[SummaryTransaction] = []
    creditor_idx = 0
    debtor_idx = 0
    while creditor_idx < len(creditors) and debtor_idx < len(debtors):
      creditor_user, credit_amount = creditors[creditor_idx]
      debtor_user, debt_amount = debtors[debtor_idx]

      transfer_amount = min(credit_amount, debt_amount)
      if transfer_amount > 0:
        transactions.append(
          SummaryTransaction(
            from_user=debtor_user,
            to_user=creditor_user,
            amount=transfer_amount,
          )
        )
      new_credit_amount = credit_amount - transfer_amount
      new_debt_amount = debt_amount - transfer_amount
      creditors[creditor_idx] = (creditor_user, new_credit_amount)
      debtors[debtor_idx] = (debtor_user, new_debt_amount)

      if new_credit_amount == 0:
        creditor_idx += 1
      if new_debt_amount == 0:
        debtor_idx += 1

    return transactions
