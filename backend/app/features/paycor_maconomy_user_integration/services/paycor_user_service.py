"""Orchestrate Paycor source data for Maconomy Users."""

import asyncio
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.features.paycor_integration.services.maconomy_employee_service import (
    MaconomyEmployeeService,
    MaconomyEmployeeServiceError,
)
from app.features.paycor_integration.services.paycor_employee_service import (
    PaycorService,
    PaycorServiceError,
)
from app.features.paycor_maconomy_user_integration.constants import (
    PAYCOR_USER_TYPE_FIELD_NAME,
)
from app.features.paycor_maconomy_user_integration.mappers.user_mapping import (
    UserMappingError,
    build_user_type_lookup,
    extract_paycor_termination_date,
    map_maconomy_user_card_payload,
    map_paycor_user_employee,
    map_paycor_user_type,
)
from app.features.paycor_maconomy_user_integration.services.user_mapping_service import (
    UserMappingServiceError,
    get_mapping_by_employee_number,
)


class PaycorUserServiceError(Exception):
    """Raised when Paycor User source retrieval cannot start."""


class PaycorUserService:
    """Retrieve and combine Paycor User source data."""

    def __init__(
        self,
        paycor_service: PaycorService | None = None,
        maconomy_employee_service: (
            MaconomyEmployeeService | None
        ) = None,
    ) -> None:
        self.paycor_service = (
            paycor_service or PaycorService()
        )
        self.maconomy_employee_service = (
            maconomy_employee_service
            or MaconomyEmployeeService()
        )
        self.settings = get_settings()

    async def get_user_payload_by_employee_number(
        self,
        session: AsyncSession,
        *,
        paycor_employee_number: str,
    ) -> dict[str, Any]:
        """Return a Maconomy User payload without creating it."""

        normalized_employee_number = str(
            paycor_employee_number
        ).strip()

        if not normalized_employee_number:
            raise PaycorUserServiceError(
                "Paycor employee number is required"
            )

        legal_entity_id = self._get_legal_entity_id()

        try:
            mapping = await get_mapping_by_employee_number(
                session,
                legal_entity_id=legal_entity_id,
                paycor_employee_number=(
                    normalized_employee_number
                ),
            )

        except UserMappingServiceError as exc:
            raise PaycorUserServiceError(
                str(exc)
            ) from exc

        if mapping is None:
            raise PaycorUserServiceError(
                "Paycor Employee mapping was not found"
            )

        maconomy_employee_number = str(
            mapping.maconomy_employee_number or ""
        ).strip()

        if not maconomy_employee_number:
            raise PaycorUserServiceError(
                "Maconomy Employee mapping is missing or "
                "incomplete"
            )

        paycor_user_type = str(
            mapping.paycor_user_type or ""
        ).strip()

        if not paycor_user_type:
            raise PaycorUserServiceError(
                "Stored Paycor User Type is missing"
            )

        try:
            maconomy_user_type = map_paycor_user_type(
                paycor_user_type
            )

        except UserMappingError as exc:
            raise PaycorUserServiceError(str(exc)) from exc

        try:
            maconomy_employee = await (
                self.maconomy_employee_service
                .get_employee_by_number(
                    maconomy_employee_number
                )
            )

        except MaconomyEmployeeServiceError as exc:
            raise PaycorUserServiceError(
                "Unable to retrieve the mapped Maconomy Employee"
            ) from exc

        if maconomy_employee is None:
            raise PaycorUserServiceError(
                "Mapped Maconomy Employee was not found"
            )

        try:
            return map_maconomy_user_card_payload(
                maconomy_employee,
                maconomy_user_type=maconomy_user_type,
                termination_date=(
                    mapping.paycor_termination_date
                ),
            )

        except UserMappingError as exc:
            raise PaycorUserServiceError(str(exc)) from exc

    async def get_user_candidates(
        self,
    ) -> dict[str, Any]:
        """Return normalized Paycor candidates for User creation."""

        legal_entity_id = self._get_legal_entity_id()

        try:
            (
                employees,
                custom_field_records,
            ) = await asyncio.gather(
                self.paycor_service
                .get_user_source_employees(),
                self.paycor_service
                .get_legal_entity_custom_fields(
                    legal_entity_id=legal_entity_id,
                    field_names=[
                        PAYCOR_USER_TYPE_FIELD_NAME
                    ],
                ),
            )

        except PaycorServiceError as exc:
            raise PaycorUserServiceError(
                "Unable to retrieve Paycor User source data"
            ) from exc

        (
            user_types_by_employee,
            skipped_custom_fields,
        ) = build_user_type_lookup(
            custom_field_records,
            expected_legal_entity_id=legal_entity_id,
        )
        custom_field_errors = (
            self._build_custom_field_error_lookup(
                skipped_custom_fields
            )
        )

        candidates: list[dict[str, Any]] = []
        skipped_employees: list[dict[str, Any]] = []
        matched_employee_ids: set[str] = set()

        for employee in employees:
            try:
                mapped_employee = (
                    map_paycor_user_employee(
                        employee
                    )
                )

            except UserMappingError as exc:
                skipped_employees.append(
                    {
                        "record": employee,
                        "reason": str(exc),
                    }
                )
                continue

            paycor_employee_id = mapped_employee[
                "paycorEmployeeId"
            ]

            if paycor_employee_id in matched_employee_ids:
                skipped_employees.append(
                    {
                        "record": employee,
                        "reason": (
                            "Paycor returned duplicate employee ID "
                            f"{paycor_employee_id}"
                        ),
                    }
                )
                continue

            matched_employee_ids.add(paycor_employee_id)
            user_type_record = (
                user_types_by_employee.get(
                    paycor_employee_id
                )
            )
            errors = list(
                custom_field_errors.get(
                    paycor_employee_id,
                    [],
                )
            )

            if user_type_record is None and not errors:
                errors.append(
                    "Paycor User Type is missing"
                )

            try:
                termination_date = (
                    extract_paycor_termination_date(
                        employee
                    )
                )

            except UserMappingError as exc:
                termination_date = None
                errors.append(str(exc))

            candidates.append(
                {
                    **mapped_employee,
                    "terminationDate": termination_date,
                    "paycorUserType": (
                        user_type_record.get(
                            "paycorUserType"
                        )
                        if user_type_record
                        else None
                    ),
                    "maconomyUserType": (
                        user_type_record.get(
                            "maconomyUserType"
                        )
                        if user_type_record
                        else None
                    ),
                    "userTypeDateModified": (
                        user_type_record.get(
                            "dateModified"
                        )
                        if user_type_record
                        else None
                    ),
                    "errors": errors,
                }
            )

        unmatched_custom_fields = [
            {
                "paycorEmployeeId": paycor_employee_id,
                "reason": (
                    "Paycor User Type record does not match "
                    "a retrieved employee"
                ),
            }
            for paycor_employee_id in sorted(
                set(user_types_by_employee)
                - matched_employee_ids
            )
        ]
        valid_candidates = sum(
            not candidate["errors"]
            for candidate in candidates
        )

        return {
            "legalEntityId": legal_entity_id,
            "totalEmployees": len(employees),
            "validCandidates": valid_candidates,
            "invalidCandidates": (
                len(candidates) - valid_candidates
            ),
            "records": candidates,
            "skippedEmployees": skipped_employees,
            "skippedCustomFields": skipped_custom_fields,
            "unmatchedCustomFields": (
                unmatched_custom_fields
            ),
        }

    def _get_legal_entity_id(self) -> int:
        value = self.settings.paycor_legal_entity_id

        if isinstance(value, bool):
            raise PaycorUserServiceError(
                "Paycor legal entity ID is invalid"
            )

        try:
            legal_entity_id = int(str(value).strip())

        except (TypeError, ValueError) as exc:
            raise PaycorUserServiceError(
                "Paycor legal entity ID must be an integer"
            ) from exc

        if legal_entity_id <= 0:
            raise PaycorUserServiceError(
                "Paycor legal entity ID must be positive"
            )

        return legal_entity_id

    @staticmethod
    def _build_custom_field_error_lookup(
        skipped_custom_fields: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        errors_by_employee: dict[
            str,
            list[str],
        ] = {}

        for skipped_record in skipped_custom_fields:
            record = skipped_record.get("record")

            if not isinstance(record, dict):
                continue

            employee = record.get("employee")

            if not isinstance(employee, dict):
                continue

            employee_id_value = employee.get("id")

            try:
                employee_id = str(
                    uuid.UUID(
                        str(employee_id_value)
                    )
                )

            except (TypeError, ValueError):
                continue

            reason = str(
                skipped_record.get("reason")
                or "Invalid Paycor User Type record"
            )
            errors_by_employee.setdefault(
                employee_id,
                [],
            ).append(reason)

        return errors_by_employee
