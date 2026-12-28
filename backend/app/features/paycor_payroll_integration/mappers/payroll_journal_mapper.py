"""Mappers for Paycor Payroll data to Maconomy General Journal format."""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from app.features.paycor_payroll_integration.constants import (
    DEFAULT_COMPANY_NUMBER,
    DEFAULT_ENTITY_NAME,
    DEFAULT_TRANSACTION_TYPE,
    DEFAULT_TYPE_OF_ENTRY,
    EXCLUDED_ACCOUNT_OR_DEPT_VALUES,
    WORK_LOCATION_MAPPING,
)

# Scheduler runs in America/New_York (e.g., 23:00 ET on 15th/last); using ET prevents UTC next-day rollover.
_EASTERN_TZ = ZoneInfo("America/New_York")


def format_iso_datetime(value: str | datetime | None = None) -> str:
    """Format a date/datetime into Paycor's required ISO-8601 format (YYYY-MM-DDTHH:MM:SS).
    If no date is provided:
      - When running on or before the 15th (ET): defaults to the 1st of the current month (YYYY-MM-01T00:00:00)
      - When running after the 15th (ET): defaults to the 16th of the current month (YYYY-MM-16T00:00:00)
    """
    if not value:
        now = datetime.now(_EASTERN_TZ)
        start_day = 1 if now.day <= 15 else 16
        period_start = now.replace(day=start_day, hour=0, minute=0, second=0, microsecond=0)
        return period_start.strftime("%Y-%m-%dT00:00:00")

    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%S")

    str_val = str(value).strip()
    if "T" in str_val:
        return str_val

    if len(str_val) == 10 and str_val.count("-") == 2:
        return f"{str_val}T00:00:00"

    return str_val


def _build_transformed_record(
    record: dict[str, Any],
    *,
    account_number: str,
    worklocation: str,
    dept: str,
    actual_dept_number: str,
    stkh: str | None,
) -> dict[str, Any]:
    """Return a copy of the original GL record enriched with parsed routing fields."""
    return {
        **record,
        "account_number": account_number,
        "worklocation": worklocation,
        "dept": dept,
        "actual_dept_number": actual_dept_number,
        "stkh": stkh,
    }


def parse_account_no_dash(
    record: dict[str, Any],
    raw_acc: str,
    actual_dept_number: str,
) -> dict[str, Any]:
    """Format 1 (e.g. 1019, 2019): no dash in accountNumber.

    Keep account_number as-is and extract the last 2 digits from departmentCode
    (e.g. 500121 -> worklocation='2', dept='1'); fallback '-' if missing or < 2 digits.
    """
    account_number = raw_acc[:4] if (len(raw_acc) == 6 and raw_acc.isdigit()) else raw_acc

    if len(actual_dept_number) >= 2 and actual_dept_number[-2:].isdigit():
        workloc, dept = actual_dept_number[-2], actual_dept_number[-1]
    else:
        workloc, dept = DEFAULT_ENTITY_NAME, DEFAULT_ENTITY_NAME

    return _build_transformed_record(
        record,
        account_number=account_number,
        worklocation=workloc,
        dept=dept,
        actual_dept_number=actual_dept_number,
        stkh=None,
    )


def parse_account_single_dash(
    record: dict[str, Any],
    parts: list[str],
    actual_dept_number: str,
) -> dict[str, Any] | None:
    """Format 2 (e.g. 1020-12): single dash -> acc=1020, workloc=1, dept=2, stkh=None."""
    acc, code = parts[0].strip(), parts[1].strip()
    if len(code) < 2 or not code[:2].isdigit():
        return None
    return _build_transformed_record(
        record,
        account_number=acc,
        worklocation=code[0],
        dept=code[1],
        actual_dept_number=actual_dept_number,
        stkh=None,
    )


def parse_account_two_dashes(
    record: dict[str, Any],
    parts: list[str],
    actual_dept_number: str,
) -> dict[str, Any] | None:
    """Format 3 (e.g. 5019-12-100): two dashes -> acc=5019, workloc=1, dept=2, stkh=100."""
    acc, code, stkh = parts[0].strip(), parts[1].strip(), parts[2].strip()
    if len(code) < 2 or not code[:2].isdigit():
        return None
    return _build_transformed_record(
        record,
        account_number=acc,
        worklocation=code[0],
        dept=code[1],
        actual_dept_number=actual_dept_number,
        stkh=stkh or None,
    )


def parse_account_three_dashes(
    record: dict[str, Any],
    parts: list[str],
    actual_dept_number: str,
) -> None:
    """Format 4 (e.g. 2019-12-45-100): excluded for now until client confirms mapping."""
    return None


def transform_gl_record(record: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Filter excluded accounts/departments and dispatch to the 4 account-format parsers."""
    raw_acc = str(
        record.get("accountNumber")
        or record.get("account_number")
        or record.get("account")
        or record.get("glAccount")
        or ""
    ).strip()
    raw_dept = str(
        record.get("departmentCode")
        or record.get("department_code")
        or ""
    ).strip()

    if raw_acc.upper() in EXCLUDED_ACCOUNT_OR_DEPT_VALUES:
        return None, f"Excluded or missing accountNumber '{raw_acc}'"
    if raw_dept.upper() in {v for v in EXCLUDED_ACCOUNT_OR_DEPT_VALUES if v != ""}:
        return None, f"Excluded departmentCode '{raw_dept}'"

    parts = [p.strip() for p in raw_acc.split("-")]
    dash_count = len(parts) - 1

    if dash_count == 0:
        return parse_account_no_dash(record, parts[0], raw_dept), None
    if dash_count == 1:
        parsed = parse_account_single_dash(record, parts, raw_dept)
        return (parsed, None) if parsed else (None, f"Invalid 1-dash code in '{raw_acc}'")
    if dash_count == 2:
        parsed = parse_account_two_dashes(record, parts, raw_dept)
        return (parsed, None) if parsed else (None, f"Invalid 2-dash code in '{raw_acc}'")
    if dash_count == 3:
        parse_account_three_dashes(record, parts, raw_dept)
        return None, f"3-dash account format skipped: '{raw_acc}'"

    return None, f"Unsupported accountNumber format '{raw_acc}'"


def group_transformed_gl_records(
    records: list[dict[str, Any]],
) -> dict[tuple[str, str, str, str | None], list[dict[str, Any]]]:
    """Group transformed GL records by (dept, account_number, worklocation, stkh)."""
    grouped: dict[tuple[str, str, str, str | None], list[dict[str, Any]]] = {}
    for record in records:
        key = (
            str(record.get("dept") or DEFAULT_ENTITY_NAME),
            str(record.get("account_number") or ""),
            str(record.get("worklocation") or DEFAULT_ENTITY_NAME),
            record.get("stkh"),
        )
        grouped.setdefault(key, []).append(record)
    return grouped


def _to_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value).strip())


def summarize_account_gl_records(
    account_number: str,
    records: list[dict[str, Any]],
    default_entry_date: str | None = None,
    department_description: str | None = None,
    entity_name: str | None = None,
    work_location: str | None = None,
    stkh: str | None = None,
) -> dict[str, Any] | None:
    """Summarize all Paycor GL records for a single group into one Maconomy journal line.

    Calculates Net = sum(Debit) - sum(Credit) using Decimal precision.
      - If Net > 0: debitbase = Net, creditbase = 0.0
      - If Net < 0: debitbase = 0.0, creditbase = abs(Net)
      - If Net == 0.00: returns None (line suppressed).
    """
    total_net = Decimal("0")
    entry_date: str | None = None

    for record in records:
        raw_debit = _to_decimal(record.get("debitAmount"))
        raw_credit = _to_decimal(record.get("creditAmount"))
        raw_amount = record.get("amount")

        if raw_amount is not None and raw_debit == Decimal("0") and raw_credit == Decimal("0"):
            total_net += _to_decimal(raw_amount)
        else:
            total_net += ((-raw_debit) - raw_credit)

        if not entry_date:
            d = record.get("checkDate") or record.get("entryDate")
            if d:
                entry_date = str(d).split("T")[0]
#deb-cred logic
    if not entry_date:
        raw_fallback = default_entry_date or datetime.now(_EASTERN_TZ).strftime("%Y-%m-%d")
        entry_date = str(raw_fallback).split("T")[0].strip()
    elif "T" in str(entry_date):
        entry_date = str(entry_date).split("T")[0]

    total_net = total_net.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if total_net == Decimal("0.00"):
        return None

    if total_net > Decimal("0"):
        debit_val = float(total_net * Decimal("100"))
        credit_val = 0.0
    else:
        debit_val = 0.0
        credit_val = float(-total_net * Decimal("100"))

    # Description ('entrytext'): actual_dept_number (with '(stkh)' if stakeholder present, e.g. 500112(100))
    actual_dept = str(records[0].get("actual_dept_number") or "").strip() if records else ""
    if actual_dept:
        line_desc = f"{actual_dept}({stkh})" if stkh else actual_dept
    elif department_description and department_description.strip():
        base_desc = department_description.strip()
        line_desc = f"{base_desc}({stkh})" if stkh else base_desc
    else:
        line_desc = (
            records[0].get("description")
            or records[0].get("accountDescription")
            or f"Payroll Summary - {account_number}"
        )

    final_entity = entity_name or DEFAULT_ENTITY_NAME
    mapped_spec4 = WORK_LOCATION_MAPPING.get(str(work_location or "").strip(), DEFAULT_ENTITY_NAME)

    return {
        "accountnumber": account_number,
        "debitbase": debit_val,
        "creditbase": credit_val,
        "entrydate": entry_date,
        "entrytext": str(line_desc).strip()[:100],
        "typeofentry": DEFAULT_TYPE_OF_ENTRY,
        "entityname": final_entity,
        "specification4name": mapped_spec4,
        "localspec10name": str(stkh).strip() if stkh else DEFAULT_ENTITY_NAME,
    }


def map_paycor_gl_to_maconomy_card(
    planner_id: str,
    company_number: str = DEFAULT_COMPANY_NUMBER,
    transaction_date: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Map Paycor payroll run details to Maconomy General Journal card header."""
    # Maconomy expects postingdate as YYYY-MM-DD only — strip time portion if present
    raw_date = transaction_date or datetime.now(_EASTERN_TZ).strftime("%Y-%m-%d")
    date_val = str(raw_date).split("T")[0].strip()
    desc = description or f"Paycor Payroll Summary - {date_val}"

    return {
        "companynumber": company_number,
        "automaticvouchervar": True,
        "entrytotalcontrol": 0,
        "remark1": desc[:100],
        "postingdate": date_val,
        "defaulttransactiontype": DEFAULT_TRANSACTION_TYPE,
    }
