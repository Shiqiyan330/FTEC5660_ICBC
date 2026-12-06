from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from decimal import Decimal
import json
import sqlite3
import sys
from threading import Barrier

import pytest

from case_security.model_budget_ledger import BudgetLedgerError, ModelBudgetLedger, main


def test_parallel_threads_can_share_ledger_and_keep_committed_cap(tmp_path):
    path = tmp_path / "shared.sqlite"
    ledger = ModelBudgetLedger.initialize(path, cap_cny=Decimal("3"))
    start = Barrier(8, timeout=10)

    def reserve():
        start.wait()
        return ledger.reserve(Decimal("0.6"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = [pool.submit(reserve) for _ in range(8)]
        assert sum(future.result() for future in pending) == 5
    reopened = ModelBudgetLedger(path, cap_cny=Decimal("3"))
    assert reopened.status()["reserved_cny"] == "3.000000"
    assert not reopened.reserve(Decimal("0.000001"))


def test_busy_local_reservation_gate_leaves_balance_untouched(tmp_path, monkeypatch):
    path = tmp_path / "shared.sqlite"
    ledger = ModelBudgetLedger.initialize(path, cap_cny=Decimal("1"))
    monkeypatch.setattr("case_security.model_budget_ledger.LOCK_TIMEOUT_SECONDS", 0.01)
    with ledger._reservation_gate:
        with pytest.raises(BudgetLedgerError, match="^budget_ledger_unavailable$"):
            ledger.reserve(Decimal("0.5"))
    assert ledger.status()["reserved_cny"] == "0.000000"
    assert ledger.reserve(Decimal("0.5"))


def _reserve_shared(path):
    return ModelBudgetLedger(path, cap_cny=Decimal("3")).reserve(Decimal("0.6"))


def test_reservations_survive_reopen_and_cap_mismatch(tmp_path):
    path = tmp_path / "usage.sqlite"
    ledger = ModelBudgetLedger.initialize(path, cap_cny=Decimal("15"))
    assert ledger.reserve(Decimal("14.999998"))
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_cap_mismatch$"):
        ModelBudgetLedger(path, cap_cny=Decimal("14"))
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_already_exists$"):
        ModelBudgetLedger.initialize(path, cap_cny=Decimal("15"))

    reopened = ModelBudgetLedger(path, cap_cny=Decimal("15"))
    assert not reopened.reserve(Decimal("0.000003"))
    assert reopened.reserve(Decimal("0.000002"))
    assert not ledger.reserve(Decimal("0.000001"))


def test_parallel_processes_cannot_overreserve_a_shared_ledger(tmp_path):
    path = tmp_path / "shared.sqlite"
    ModelBudgetLedger.initialize(path, cap_cny=Decimal("3"))
    with ProcessPoolExecutor(max_workers=4) as pool:
        admitted = list(pool.map(_reserve_shared, [path] * 12))
    assert admitted.count(True) == 5
    assert not ModelBudgetLedger(path, cap_cny=Decimal("3")).reserve(Decimal("0.000001"))


def test_unavailable_ledger_fails_closed(tmp_path):
    path = tmp_path / "unreadable.sqlite"
    path.write_bytes(b"unrelated content")
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_unavailable$"):
        ModelBudgetLedger(path, cap_cny=Decimal("1"))
    assert path.read_bytes() == b"unrelated content"

    ledger_path = tmp_path / "missing.sqlite"
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_unavailable$"):
        ModelBudgetLedger(ledger_path, cap_cny=Decimal("1"))
    assert not ledger_path.exists()
    ledger = ModelBudgetLedger.initialize(ledger_path, cap_cny=Decimal("1"))
    ledger_path.unlink()
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_unavailable$"):
        ledger.reserve(Decimal("0.5"))
    assert not ledger_path.exists()


def test_foreign_database_and_invalid_precision_are_rejected(tmp_path):
    path = tmp_path / "foreign.sqlite"
    with sqlite3.connect(path) as database:
        database.execute("CREATE TABLE unrelated (id INTEGER)")
    database.close()
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_unavailable$"):
        ModelBudgetLedger(path, cap_cny=Decimal("1"))

    new_path = tmp_path / "usage.sqlite"
    new_path.touch()
    with pytest.raises(BudgetLedgerError, match="^budget_ledger_already_exists$"):
        ModelBudgetLedger.initialize(new_path, cap_cny=Decimal("1"))
    new_path.unlink()
    for cap in ("0", "15.000001", "0.0000001", "NaN"):
        with pytest.raises(BudgetLedgerError, match="^invalid_budget_ledger_cap$"):
            ModelBudgetLedger.initialize(new_path, cap_cny=Decimal(cap))
    assert not new_path.exists()
    ledger = ModelBudgetLedger.initialize(new_path, cap_cny=Decimal("1"))
    with pytest.raises(BudgetLedgerError, match="^invalid_budget_reservation$"):
        ledger.reserve(Decimal("0.5000001"))
    assert ledger.reserve(Decimal("1"))


def test_init_cli_does_not_print_the_path(tmp_path, monkeypatch, capsys):
    path = tmp_path / "usage.sqlite"
    monkeypatch.setattr(sys, "argv", ["model_budget_ledger.py", "init", "--path", str(path), "--cap-cny", "1.5"])
    main()
    assert capsys.readouterr().out == "Budget ledger initialized\n"
    with pytest.raises(SystemExit) as failed:
        main()
    assert failed.value.code == 2
    assert capsys.readouterr().err == "budget_ledger_already_exists\n"

    assert ModelBudgetLedger(path, cap_cny=Decimal("1.5")).reserve(Decimal("0.5"))
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["model_budget_ledger.py", "status", "--path", str(path), "--cap-cny", "1.5"])
    main()
    assert json.loads(capsys.readouterr().out) == {
        "cap_cny": "1.500000", "reserved_cny": "0.500000", "remaining_cny": "1.000000",
    }
    assert path.read_bytes() == before
