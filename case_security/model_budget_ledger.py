"""Durable reservation accounting for a shared paid evaluation budget."""

import argparse
from contextlib import closing, contextmanager
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3
from threading import Lock
from time import monotonic


MAX_BUDGET_CNY = Decimal("15")
MAX_BUDGET_MICROS = 15_000_000
LOCK_TIMEOUT_SECONDS = 5


class BudgetLedgerError(RuntimeError):
    """Reason code safe to display at the command line."""


def _micro_cny(amount: Decimal, reason: str) -> int:
    if not isinstance(amount, Decimal) or not amount.is_finite() or not 0 < amount <= MAX_BUDGET_CNY:
        raise BudgetLedgerError(reason)
    fixed = format(amount, ".6f")
    if Decimal(fixed) != amount:
        raise BudgetLedgerError(reason)
    return int(fixed.replace(".", ""))


def _ledger_path(path: str | Path) -> Path:
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        raise BudgetLedgerError("budget_ledger_unavailable") from None


@contextmanager
def _transaction(path: Path, *, write: bool, timeout: float = LOCK_TIMEOUT_SECONDS):
    try:
        mode = "rw" if write else "ro"
        uri = f"{path.as_uri()}?mode={mode}"
        with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as database, database:
            if write:
                database.execute("PRAGMA synchronous = EXTRA")
            database.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield database
    except (sqlite3.Error, OSError):
        raise BudgetLedgerError("budget_ledger_unavailable") from None


class ModelBudgetLedger:
    """Share one database path across invocations and retain every admitted cost."""

    def __init__(self, path: str | Path, *, cap_cny: Decimal):
        self._cap = _micro_cny(cap_cny, "invalid_budget_ledger_cap")
        self._path = _ledger_path(path)
        self._reservation_gate = Lock()
        # Read-write open permits SQLite to roll back a hot journal after an interrupted run.
        with _transaction(self._path, write=True) as database:
            self._reserved(database)

    @classmethod
    def initialize(cls, path: str | Path, *, cap_cny: Decimal) -> "ModelBudgetLedger":
        """Create the ledger once at an unused path."""
        cap = _micro_cny(cap_cny, "invalid_budget_ledger_cap")
        target = _ledger_path(path)
        try:
            with target.open("xb"):
                pass
        except FileExistsError:
            raise BudgetLedgerError("budget_ledger_already_exists") from None
        except OSError:
            raise BudgetLedgerError("budget_ledger_unavailable") from None
        with _transaction(target, write=True) as database:
            database.execute("""
                CREATE TABLE budget (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    cap_micros INTEGER NOT NULL CHECK (cap_micros BETWEEN 1 AND 15000000),
                    reserved_micros INTEGER NOT NULL CHECK (reserved_micros BETWEEN 0 AND cap_micros)
                )
            """)
            database.execute("INSERT INTO budget VALUES (1, ?, 0)", (cap,))
            database.execute("PRAGMA user_version = 1")
        return cls(target, cap_cny=cap_cny)

    def _reserved(self, database):
        version, = database.execute("PRAGMA user_version").fetchone()
        if version != 1:
            raise BudgetLedgerError("budget_ledger_unavailable")
        state = database.execute("SELECT cap_micros, reserved_micros FROM budget WHERE singleton = 1").fetchone()
        if state is None or any(type(value) is not int for value in state):
            raise BudgetLedgerError("budget_ledger_unavailable")
        cap, reserved = state
        if not 0 <= reserved <= cap <= MAX_BUDGET_MICROS or cap == 0:
            raise BudgetLedgerError("budget_ledger_unavailable")
        if cap != self._cap:
            raise BudgetLedgerError("budget_ledger_cap_mismatch")
        return reserved

    def reserve(self, amount_cny: Decimal) -> bool:
        """Return True only after the debit is committed. A denial changes no totals."""
        amount = _micro_cny(amount_cny, "invalid_budget_reservation")
        # Serialize callers sharing this instance before they enter SQLite's busy wait.
        deadline = monotonic() + LOCK_TIMEOUT_SECONDS
        if not self._reservation_gate.acquire(timeout=LOCK_TIMEOUT_SECONDS):
            raise BudgetLedgerError("budget_ledger_unavailable")
        try:
            with _transaction(self._path, write=True, timeout=max(0, deadline - monotonic())) as database:
                reserved = self._reserved(database)
                if reserved + amount > self._cap:
                    return False
                database.execute("UPDATE budget SET reserved_micros = ? WHERE singleton = 1", (reserved + amount,))
        finally:
            self._reservation_gate.release()
        return True

    def status(self) -> dict[str, str]:
        with _transaction(self._path, write=False) as database:
            reserved = self._reserved(database)
        return {
            "cap_cny": format(Decimal(self._cap).scaleb(-6), "f"),
            "reserved_cny": format(Decimal(reserved).scaleb(-6), "f"),
            "remaining_cny": format(Decimal(self._cap - reserved).scaleb(-6), "f"),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "status"))
    parser.add_argument("--path", type=Path, required=True)
    parser.add_argument("--cap-cny", required=True)
    args = parser.parse_args()
    try:
        cap = Decimal(args.cap_cny)
        if args.action == "init":
            ModelBudgetLedger.initialize(args.path, cap_cny=cap)
            print("Budget ledger initialized")
        else:
            print(json.dumps(ModelBudgetLedger(args.path, cap_cny=cap).status()))
    except InvalidOperation:
        parser.exit(2, "invalid_budget_ledger_cap\n")
    except BudgetLedgerError as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
