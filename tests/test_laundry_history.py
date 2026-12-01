"""Personal history from the Kombine Flex account statement and notifications."""

from datetime import datetime
from decimal import Decimal

import pytest
from freezegun import freeze_time
from support import kombine_session, load_json

from custom_components.laundry_hub.providers.kombine_flex import KombineFlexProvider


async def _snapshot(statement):
    messages = load_json("kombine/messages1.json")
    for section in messages["Sections"]:
        for row in section["Rows"]:
            if "Columns2" in row:
                cells = row["Columns2"]["Cells"]
                cells[:] = [cell.replace("Vaskemaskine 2", "Vaskemaskine 1") for cell in cells]
    session = kombine_session(**{"User/Statement5": statement, "User/Messages1": messages})
    provider = KombineFlexProvider({"session": "fixture-session"}, session=session)
    return await provider.async_fetch_snapshot()


@freeze_time("2026-11-30 12:00:00")
async def test_statement_price_and_notification_form_a_completed_run():
    snapshot = await _snapshot(load_json("kombine/statement5.json"))
    run = snapshot.history[0]
    assert run.machine == "Vaskemaskine 1"
    assert run.machine_id == "tok-wash-1"
    assert run.venue_id == "testvej_1"
    assert run.started == datetime.fromisoformat("2026-11-29T18:08:00+01:00")
    assert run.finished == datetime.fromisoformat("2026-11-29T18:54:00+01:00")
    assert run.finished.isoformat() == "2026-11-29T18:54:00+01:00"
    assert run.duration_min == 46
    assert run.programme == "Program 1, Wool, 30°C"
    assert run.price == Decimal("12.00")
    assert run.currency == "DKK"
    assert snapshot.history_prices is True
    assert sum(r.started is not None for r in snapshot.history) == 3  # no payment rows
    assert snapshot.history_periods[0].label == "2026-11-29"
    assert snapshot.history_periods[0].total == Decimal("12.00")


@pytest.mark.parametrize("currency", ["DKK", None])
@freeze_time("2026-11-30 12:00:00")
async def test_statement_excludes_adjustments_from_runs_and_period_totals(currency):
    statement = load_json("kombine/statement5.json")
    receipt, payment, _ = statement["Receipts"]
    machine = receipt["Lines"][0]
    receipt["Lines"].extend(
        [
            payment["Payments"][0],
            {**machine, "Time": "10:45", "Amount": -500},
            {**machine, "Time": "11:45", "Amount": 200, "Returned": True},
            {**machine, "Time": "12:45", "Unit": "Vask saldo", "Amount": 500},
        ]
    )
    receipt["LinesTotal"] = 1200 - 500 + 200 + 500
    receipt["Currency"] = statement["Currency"] = currency
    snapshot = await _snapshot(statement)
    runs = [run for run in snapshot.history if run.started is not None and run.started.month == 11]
    assert [(run.machine, run.price) for run in runs] == [
        ("Vaskemaskine 1", Decimal("12.00") if currency else None)
    ]
    if currency:
        assert snapshot.history_periods[0].total == Decimal("12.00")
    else:
        assert all(period.label != "2026-11-29" for period in snapshot.history_periods)


@freeze_time("2026-11-30 12:00:00")
async def test_statement_alone_does_not_invent_a_finish_time():
    snapshot = await _snapshot(load_json("kombine/statement5.json"))
    run = next(r for r in snapshot.history if r.price == Decimal("11.00"))
    assert run.started.isoformat() == "2026-09-14T15:02:00+02:00"
    assert run.finished is None
    assert run.duration_min == 55


@pytest.mark.parametrize("statement", [{"Return": 103}, {"Return": 208}])
@freeze_time("2026-11-30 12:00:00")
async def test_empty_or_unavailable_statement_keeps_notification_history(statement):
    snapshot = await _snapshot(statement)
    assert snapshot.history_prices is False
    assert not snapshot.history_periods
    assert snapshot.history
    assert all(r.started is None and r.finished and r.price is None for r in snapshot.history)


@freeze_time("2026-11-30 12:00:00")
async def test_missing_line_amount_does_not_become_zero_or_prevent_matching():
    statement = load_json("kombine/statement5.json")
    for receipt in statement["Receipts"]:
        for line in receipt.get("Lines", []):
            line.pop("Amount")
    snapshot = await _snapshot(statement)
    run = snapshot.history[0]
    assert (run.price, run.duration_min) == (None, 46)
    assert snapshot.history_prices is False


@freeze_time("2026-11-30 12:00:00")
async def test_equal_charge_times_are_not_deduped_or_assigned_an_ambiguous_finish():
    statement = load_json("kombine/statement5.json")
    receipt = statement["Receipts"][0]
    receipt["Lines"].append({**receipt["Lines"][0], "Amount": 800})
    snapshot = await _snapshot(statement)
    runs = [
        run
        for run in snapshot.history
        if (run.started or run.finished).day == 29 and run.machine == "Vaskemaskine 1"
    ]
    assert {run.price for run in runs} == {Decimal("12"), Decimal("8")}
    assert all(run.finished is None for run in runs)
