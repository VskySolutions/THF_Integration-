"""Mappers for Paycor Payroll data to Maconomy General Journal format."""

from datetime import datetime, timezone
from typing import Any

from app.features.paycor_payroll_integration.constants import (
    DEFAULT_COMPANY_NUMBER,
    DEFAULT_ENTITY_NAME,
    DEFAULT_TRANSACTION_TYPE,
    DEFAULT_TYPE_OF_ENTRY,
    DEPARTMENT_TO_ENTITY_MAPPING,
)


def format_iso_datetime(value: str | datetime | None = None) -> str:
    """Format a date/datetime into Paycor's required ISO-8601 format (YYYY-MM-DDTHH:MM:SS).
    If no date is provided:
      - When running on or before the 15th: defaults to the 1st of the current month (YYYY-MM-01T00:00:00)
      - When running after the 15th (last day): defaults to the 16th of the current month (YYYY-MM-16T00:00:00)
    """
    if not value:
        now = datetime.now(timezone.utc)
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


def normalize_account_number(raw_account: str | None) -> str:
    """Normalize account number by extracting the prefix before the first dash.

    Rules:
      - '2019-12' -> '2019'
      - '5071-10-100' -> '5071'
      - '2019' (already single without dash) -> '2019' (kept as is)
      - None or empty -> 'UNASSIGNED'
    """
    if not raw_account or not str(raw_account).strip():
        return "UNASSIGNED"
    cleaned = str(raw_account).strip()
    if "-" in cleaned:
        return cleaned.split("-")[0].strip()
    return cleaned


def extract_department_and_entity(record: dict[str, Any]) -> tuple[str, str]:
    """Extract department description from record and map to Maconomy Entity code.

    Returns:
        tuple[department_description, entity_code]
        - department_description: string for Maconomy line entrytext
        - entity_code: dimension code ("1", "2", "3", "4", "5", or "-" default)
    """
    raw_dept = (
        record.get("departmentDescription")
        or record.get("department_description")
        or record.get("department")
        or record.get("departmentName")
        or record.get("departmentTitle")
    )
    if not raw_dept or not str(raw_dept).strip():
        fallback_desc = (
            record.get("description")
            or record.get("accountDescription")
            or "Default"
        )
        return str(fallback_desc).strip(), DEFAULT_ENTITY_NAME

    dept_str = str(raw_dept).strip()
    dept_lower = dept_str.lower()

    # Match department keywords to entity dimension code (e.g. assurance -> 1, tax -> 2, admin -> 3, gcs -> 4, cas -> 5)
    matched_entity = DEFAULT_ENTITY_NAME
    for keyword, code in DEPARTMENT_TO_ENTITY_MAPPING.items():
        if keyword in dept_lower:
            matched_entity = code
            break

    # If keyword didn't match directly, check if it starts with a known code like "1 - Assurance", "2 - TAX"
    if matched_entity == DEFAULT_ENTITY_NAME:
        prefix = dept_str.split("-")[0].strip().split()[0].strip()
        if prefix in DEPARTMENT_TO_ENTITY_MAPPING.values():
            matched_entity = prefix

    return dept_str, matched_entity


def group_gl_records_by_account_and_department(
    records: list[dict[str, Any]],
) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    """Group Paycor General Ledger records by (normalized accountNumber, departmentDescription, entityCode)."""
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}

    for record in records:
        acc = (
            record.get("accountNumber")
            or record.get("account_number")
            or record.get("account")
            or record.get("glAccount")
        )
        acc_key = normalize_account_number(acc)
        dept_desc, entity_code = extract_department_and_entity(record)
        group_key = (acc_key, dept_desc, entity_code)
        grouped.setdefault(group_key, []).append(record)

    return grouped


def group_gl_records_by_account(
    records: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Group Paycor General Ledger records by normalized accountNumber."""
    grouped: dict[str, list[dict[str, Any]]] = {}

    for record in records:
        acc = (
            record.get("accountNumber")
            or record.get("account_number")
            or record.get("account")
            or record.get("glAccount")
        )
        acc_key = normalize_account_number(acc)
        grouped.setdefault(acc_key, []).append(record)

    return grouped


def summarize_account_gl_records(
    account_number: str,
    records: list[dict[str, Any]],
    default_entry_date: str | None = None,
    department_description: str | None = None,
    entity_name: str | None = None,
) -> dict[str, Any] | None:
    """Summarize all Paycor GL records for a single account and department into one journal line.

    Calculates Net = Total Debits - Total Credits.
      - If Net > 0: debitbase = Net, creditbase = 0.0
      - If Net < 0: debitbase = 0.0, creditbase = abs(Net)
      - If Net == 0.0: returns None (line suppressed to prevent Maconomy zero-dollar error).
    """
    total_net = 0.0
    entry_date: str | None = None

    for record in records:
        raw_debit = float(record.get("debitAmount") or 0.0)
        raw_credit = float(record.get("creditAmount") or 0.0)
        raw_amount = record.get("amount")

        if raw_amount is not None and raw_debit == 0.0 and raw_credit == 0.0:
            total_net += float(raw_amount)
        else:
            total_net += (raw_debit - raw_credit)

        if not entry_date:
            d = record.get("checkDate") or record.get("entryDate")
            if d:
                entry_date = str(d).split("T")[0]

    if not entry_date:
        raw_fallback = default_entry_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        entry_date = str(raw_fallback).split("T")[0].strip()
    elif "T" in str(entry_date):
        entry_date = str(entry_date).split("T")[0]

    total_net = round(total_net, 2)
    if total_net == 0.0:
        return None

    if total_net > 0:
        debit_val = total_net
        credit_val = 0.0
    else:
        debit_val = 0.0
        credit_val = abs(total_net)

    # Maconomy line description ('entrytext'): use department description if available, else account description
    if department_description and department_description.strip():
        line_desc = department_description.strip()
    else:
        line_desc = (
            records[0].get("description")
            or records[0].get("accountDescription")
            or f"Payroll Summary - {account_number}"
        )

    # Entity dimension code
    final_entity = entity_name or DEFAULT_ENTITY_NAME

    return {
        "accountnumber": account_number,
        "debitbase": debit_val,
        "creditbase": credit_val,
        "entrydate": entry_date,
        "entrytext": str(line_desc).strip()[:100],
        "typeofentry": DEFAULT_TYPE_OF_ENTRY,
        "entityname": final_entity,
    }


def map_paycor_gl_to_maconomy_card(
    planner_id: str,
    company_number: str = DEFAULT_COMPANY_NUMBER,
    transaction_date: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Map Paycor payroll run details to Maconomy General Journal card header."""
    # Maconomy expects postingdate as YYYY-MM-DD only — strip time portion if present
    raw_date = transaction_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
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
