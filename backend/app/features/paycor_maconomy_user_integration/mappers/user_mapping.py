"""Map Paycor security source data for Maconomy Users."""

import uuid
from datetime import date, datetime, timezone
from typing import Any

from app.features.paycor_maconomy_user_integration.constants import (
    DEFAULT_ACCESS_CODE_EXPIRY_DATE,
    DEFAULT_EMPLOYEE_COMPANY_NUMBER,
    DEFAULT_TO_VALID_USER,
    PAYCOR_TO_MACONOMY_USER_TYPE,
    PAYCOR_USER_TYPE_FIELD_NAME,
)


class UserMappingError(ValueError):
    """Raised when Paycor User data cannot be mapped."""


def _normalize_optional_string(
    value: Any,
) -> str | None:
    if not isinstance(value, str):
        return None

    normalized_value = " ".join(value.split())
    return normalized_value or None


def _normalize_required_string(
    value: Any,
    field_name: str,
) -> str:
    normalized_value = _normalize_optional_string(
        value
    )

    if normalized_value is None:
        raise UserMappingError(
            f"Paycor {field_name} is required"
        )

    return normalized_value


def _parse_uuid(
    value: Any,
    field_name: str,
) -> str:
    normalized_value = _normalize_required_string(
        str(value) if value is not None else None,
        field_name,
    )

    try:
        return str(uuid.UUID(normalized_value))

    except ValueError as exc:
        raise UserMappingError(
            f"Paycor {field_name} must be a valid UUID"
        ) from exc


def _parse_legal_entity_id(
    value: Any,
) -> int:
    if isinstance(value, bool):
        raise UserMappingError(
            "Paycor legal entity ID is invalid"
        )

    try:
        legal_entity_id = int(str(value).strip())

    except (TypeError, ValueError) as exc:
        raise UserMappingError(
            "Paycor legal entity ID must be an integer"
        ) from exc

    if legal_entity_id <= 0:
        raise UserMappingError(
            "Paycor legal entity ID must be positive"
        )

    return legal_entity_id


def _parse_optional_datetime(
    value: Any,
    field_name: str,
) -> datetime | None:
    if value is None:
        return None

    if isinstance(value, datetime):
        parsed_value = value
    else:
        normalized_value = _normalize_optional_string(
            value
        )

        if normalized_value is None:
            return None

        try:
            parsed_value = datetime.fromisoformat(
                normalized_value.replace(
                    "Z",
                    "+00:00",
                )
            )

        except ValueError as exc:
            raise UserMappingError(
                f"Paycor {field_name} is invalid"
            ) from exc

    if parsed_value.tzinfo is not None:
        parsed_value = (
            parsed_value
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )

    return parsed_value


def map_paycor_user_type(
    value: Any,
) -> str:
    """Map one Paycor User Type to its Maconomy value."""

    paycor_user_type = _normalize_required_string(
        value,
        "User Type",
    )
    maconomy_user_type = (
        PAYCOR_TO_MACONOMY_USER_TYPE.get(
            paycor_user_type.casefold()
        )
    )

    if maconomy_user_type is None:
        raise UserMappingError(
            "Unsupported Paycor User Type: "
            f"{paycor_user_type}"
        )

    return maconomy_user_type


def map_paycor_user_type_record(
    record: dict[str, Any],
    *,
    expected_legal_entity_id: int,
) -> dict[str, Any]:
    """Map one Paycor legal-entity User Type record."""

    if not isinstance(record, dict):
        raise UserMappingError(
            "Paycor User Type record is invalid"
        )

    expected_legal_entity_id = (
        _parse_legal_entity_id(
            expected_legal_entity_id
        )
    )
    legal_entity_id = _parse_legal_entity_id(
        record.get("legalEntityId")
    )

    if legal_entity_id != expected_legal_entity_id:
        raise UserMappingError(
            "Paycor User Type legal entity ID does not "
            "match the expected legal entity"
        )

    field_name = _normalize_required_string(
        record.get("fieldName"),
        "custom field name",
    )

    if (
        field_name.casefold()
        != PAYCOR_USER_TYPE_FIELD_NAME.casefold()
    ):
        raise UserMappingError(
            "Paycor custom field is not User Type"
        )

    data_type = _normalize_optional_string(
        record.get("dataType")
    )

    if (
        data_type is not None
        and data_type.casefold()
        != "FreeFormAlphaNumeric".casefold()
    ):
        raise UserMappingError(
            "Paycor User Type data type is unsupported"
        )

    employee = record.get("employee")

    if not isinstance(employee, dict):
        raise UserMappingError(
            "Paycor custom-field employee is required"
        )

    paycor_employee_id = _parse_uuid(
        employee.get("id"),
        "custom-field employee ID",
    )
    custom_field_id = _parse_uuid(
        record.get("customFieldId"),
        "custom field ID",
    )
    paycor_user_type = _normalize_required_string(
        record.get("value"),
        "User Type",
    )

    return {
        "paycorEmployeeId": paycor_employee_id,
        "customFieldId": custom_field_id,
        "legalEntityId": legal_entity_id,
        "paycorUserType": paycor_user_type,
        "maconomyUserType": map_paycor_user_type(
            paycor_user_type
        ),
        "dateModified": _parse_optional_datetime(
            record.get("dateModified"),
            "User Type modification date",
        ),
    }


def build_user_type_lookup(
    records: list[dict[str, Any]],
    *,
    expected_legal_entity_id: int,
) -> tuple[
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
]:
    """Build User Type records indexed by Paycor employee ID."""

    user_types_by_employee: dict[
        str,
        dict[str, Any],
    ] = {}
    skipped_records: list[dict[str, Any]] = []
    conflicting_employee_ids: set[str] = set()

    for record in records:
        try:
            mapped_record = (
                map_paycor_user_type_record(
                    record,
                    expected_legal_entity_id=(
                        expected_legal_entity_id
                    ),
                )
            )

        except UserMappingError as exc:
            skipped_records.append(
                {
                    "record": record,
                    "reason": str(exc),
                }
            )
            continue

        paycor_employee_id = mapped_record[
            "paycorEmployeeId"
        ]

        if paycor_employee_id in conflicting_employee_ids:
            continue

        existing_record = user_types_by_employee.get(
            paycor_employee_id
        )

        if existing_record is None:
            user_types_by_employee[
                paycor_employee_id
            ] = mapped_record
            continue

        if (
            existing_record["paycorUserType"].casefold()
            != mapped_record["paycorUserType"].casefold()
        ):
            user_types_by_employee.pop(
                paycor_employee_id,
                None,
            )
            conflicting_employee_ids.add(
                paycor_employee_id
            )
            skipped_records.append(
                {
                    "record": record,
                    "reason": (
                        "Paycor returned conflicting User Type "
                        "values for employee "
                        f"{paycor_employee_id}"
                    ),
                }
            )
            continue

        existing_modified = existing_record.get(
            "dateModified"
        )
        mapped_modified = mapped_record.get(
            "dateModified"
        )

        if (
            mapped_modified is not None
            and (
                existing_modified is None
                or mapped_modified > existing_modified
            )
        ):
            user_types_by_employee[
                paycor_employee_id
            ] = mapped_record

    return user_types_by_employee, skipped_records


def extract_paycor_termination_date(
    employee_data: dict[str, Any],
) -> date | None:
    """Return the optional Paycor employee termination date."""

    employment_date_data = employee_data.get(
        "employmentDateData"
    )

    if employment_date_data is None:
        return None

    if not isinstance(employment_date_data, dict):
        raise UserMappingError(
            "Paycor employment date data is invalid"
        )

    termination_date_value = (
        employment_date_data.get(
            "terminationDate"
        )
    )

    if termination_date_value is None:
        return None

    if (
        isinstance(termination_date_value, datetime)
    ):
        return termination_date_value.date()

    if isinstance(termination_date_value, date):
        return termination_date_value

    normalized_value = _normalize_optional_string(
        termination_date_value
    )

    if normalized_value is None:
        return None

    try:
        return date.fromisoformat(
            normalized_value[:10]
        )

    except ValueError as exc:
        raise UserMappingError(
            "Paycor termination date is invalid"
        ) from exc


def map_paycor_user_employee(
    employee_data: dict[str, Any],
) -> dict[str, Any]:
    """Map one Paycor employee needed for User integration."""

    if not isinstance(employee_data, dict):
        raise UserMappingError(
            "Paycor employee record is invalid"
        )

    employee_id_value = (
        employee_data.get("id")
        or employee_data.get("paycorEmployeeId")
    )
    employee_number_value = employee_data.get(
        "employeeNumber"
    )

    return {
        "paycorEmployeeId": _parse_uuid(
            employee_id_value,
            "employee ID",
        ),
        "employeeNumber": _normalize_required_string(
            (
                str(employee_number_value)
                if employee_number_value is not None
                else None
            ),
            "employee number",
        ),
    }


def map_maconomy_user_card_payload(
    maconomy_employee: dict[str, Any],
    *,
    maconomy_user_type: str,
    termination_date: date | None,
) -> dict[str, Any]:
    """Build the exact Maconomy User card data payload."""

    if not isinstance(maconomy_employee, dict):
        raise UserMappingError(
            "Maconomy employee record is invalid"
        )

    email_address = _normalize_maconomy_required_string(
        maconomy_employee.get("electronicmailaddress"),
        "Maconomy employee email address",
    )
    employee_number = _normalize_maconomy_required_string(
        (
            str(maconomy_employee.get("employeenumber"))
            if maconomy_employee.get("employeenumber")
            is not None
            else None
        ),
        "Maconomy employee number",
    )
    user_type = _normalize_maconomy_required_string(
        maconomy_user_type,
        "Maconomy User Type",
    )
    date_employed = _parse_required_date(
        maconomy_employee.get("dateemployed"),
        "Maconomy employee date employed",
    )

    valid_to = termination_date or DEFAULT_TO_VALID_USER
    access_code_expiry = (
        termination_date
        or DEFAULT_ACCESS_CODE_EXPIRY_DATE
    )

    return {
        "data": {
            "nameofuser": email_address,
            "employeenumber": employee_number,
            "employeecompanynumber": (
                DEFAULT_EMPLOYEE_COMPANY_NUMBER
            ),
            "usertype": user_type,
            "fromvaliduser": date_employed.isoformat(),
            "tovaliduser": valid_to.isoformat(),
            "accesscodeexpirydate": (
                access_code_expiry.isoformat()
            ),
            "blockedaccesscode": False,
            "isadministrator": False,
            "template": False,
            "transfertopeopleplanner": False,
            "issystemuser": False,
            "userblocked": False,
        }
    }


def _parse_required_date(
    value: Any,
    field_name: str,
) -> date:
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    normalized_value = _normalize_maconomy_required_string(
        value,
        field_name,
    )

    try:
        return date.fromisoformat(normalized_value[:10])

    except ValueError as exc:
        raise UserMappingError(
            f"{field_name} is invalid"
        ) from exc


def _normalize_maconomy_required_string(
    value: Any,
    field_name: str,
) -> str:
    normalized_value = _normalize_optional_string(value)

    if normalized_value is None:
        raise UserMappingError(
            f"{field_name} is required"
        )

    return normalized_value
