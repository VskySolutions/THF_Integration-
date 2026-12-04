from collections.abc import Mapping
from decimal import Decimal, DecimalException, InvalidOperation


def map_journal_card(company_number: str) -> dict[str, str | int | bool]:
    return {
        "entrytotalcontrol": 0,
        "keeplineswhenposting": False,
        "intervalforcopying": 0,
        "invertentrieswhencopying": False,
        "companynumber": company_number, # "100",
        "createrevjournal": False,
        "postrevjournal": False,
        "automaticvouchervar": True,
        "reuseentryinformationvar": True,
    }


def map_bank_journal_line(
    payment: Mapping[str, object], *, account_number: str
) -> dict[str, str | int]:
    invoice_number = _required_text(payment.get("invoiceNumber"), "invoiceNumber")
    return {
        "typeofentry": "g",
        "accountnumber": account_number,
        "entrytext": f"SAP Concur payment {invoice_number}",
        "remark5": _required_text(payment.get("requestId"), "requestId"),
        "creditbase": _scaled_payment_amount(payment.get("paymentAmount")),
    }


def map_vendor_journal_line(payment: Mapping[str, object]) -> dict[str, str | int]:
    vendor_code = _required_text(payment.get("vendorCode"), "vendorCode")
    invoice_number = _required_text(payment.get("invoiceNumber"), "invoiceNumber")
    return {
        "typeofentry": "p",
        "accountnumber": vendor_code,
        "reconcilevendorinvoicenumber": invoice_number,
        "entrytext": f"SAP Concur payment {invoice_number}",
        "remark5": _required_text(payment.get("requestId"), "requestId"),
    }


def _required_text(value: object, field: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise ValueError(f"{field} is required")
    return text


def _scaled_payment_amount(value: object) -> int:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("paymentAmount must be numeric") from exc

    if not amount.is_finite() or amount <= 0:
        raise ValueError("paymentAmount must be finite and positive")

    try:
        scaled_amount = amount * 100
    except DecimalException as exc:
        raise ValueError("paymentAmount is outside the supported range") from exc
    if scaled_amount != scaled_amount.to_integral_value():
        raise ValueError("paymentAmount × 100 must be a whole number")
    return int(scaled_amount)
