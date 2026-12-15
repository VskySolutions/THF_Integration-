from typing import Any

DEFAULT_LOCATION_CODE = "-"
DEFAULT_EXPENSE_TYPE_CODE = "-"


def map_concur_expense_to_maconomy_expense(
    expense_data: dict[str, Any],
    expense_sheet_number: str | None = None,
    employee_number: str | None = None,
    job_number: str | None = None,
    task_code: str | None = None,
    *,
    entity_name: str | None = None,
    location_code: str | None = None,
) -> dict[str, Any]:
    expense_id = expense_data.get("expenseId")
    transaction_date = expense_data.get("transactionDate")
    amount = expense_data.get("approvedAmount", {}).get("value")
    currency = expense_data.get("approvedAmount", {}).get("currencyCode")
    exchangerate = expense_data.get("exchangerate", {}).get("value")
    business_purpose = expense_data.get("businessPurpose")
    vendor_description = expense_data.get("vendor", {}).get("description")

    if not expense_id:
        raise ValueError("SAP Concur expense_id are required")
    if not job_number or not str(job_number).strip():
        raise ValueError("Maconomy job number is required")
    if not task_code or not str(task_code).strip():
        raise ValueError("Maconomy task code is required")

    # Start with base payload
    payload_data = {
        "text": str(business_purpose),
        "specification4name": location_code or DEFAULT_LOCATION_CODE,
        "entrydate": str(transaction_date),
        "entityname": entity_name or "-",
        "currency": str(currency),
        "unitpricecurrency": float(amount)* 100 if amount is not None else 0.0,
        "numberof": float(exchangerate) if exchangerate is not None else 1.0,
        "expensesheetlinetext10": str(expense_id) if expense_id else "",
        "jobnumber": str(job_number).strip(),
        "taskname": str(task_code).strip(),
        "remark1": str(vendor_description)
    }

    return {
        "data": payload_data,
        "offset":0,"limit":100,"row":"end"    
    }

