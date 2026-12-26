"""Orchestrate Paycor employee creation and updates in Maconomy."""

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.features.integration_services.constants import (
    IntegrationServiceIdentifier,
)
from app.features.integration_services.services.integration_service import (
    get_active_service,
)
from app.features.paycor_integration.constants import (
    EmpVendorCreationStatus,
    EmployeeDimensionsAssignmentStatus,
    IntegrationAction,
    IntegrationStatus,
    PurposeCreationStatus,
    SAPConcurUserCreationStatus,
    Spec5CreationStatus,
)
from app.features.paycor_integration.mappers import (
    EmployeeAnnualHoursMappingError,
    EmployeeAddressMappingError,
    map_annual_hours_to_fixed_working_time,
    map_paycor_employee,
    map_paycor_primary_address,
)
from app.features.paycor_integration.mappers.employee_mapper import (
    resolve_department_entity,
)
from app.features.paycor_integration.models.employee_mapping_log import (
    PaycorEmployeeMappingLog,
)
from app.features.paycor_integration.services import (
    employee_mapping_service,
    integration_log_service,
)
from app.features.paycor_integration.services.maconomy_employee_service import (
    MaconomyCountryLookups,
    MaconomyEmployeeService,
    MaconomyEmployeeServiceError,
)
from app.features.paycor_integration.services.maconomy_vendor_service import (
    MaconomyVendorService,
)
from app.features.paycor_integration.services.maconomy_specification5_service import (
    MaconomySpecification5Service,
)
from app.features.paycor_integration.services.specification5_log_service import (
    Specification5LogService,
)
from app.features.paycor_integration.services.maconomy_purpose_service import (
    MaconomyPurposeService,
)
from app.features.paycor_integration.services.purpose_log_service import (
    PurposeLogService,
)
from app.features.paycor_integration.services.sap_concur_employee_log_service import (
    SAPConcurEmployeeLogService,
)
from app.features.sap_concur_employee_integration.services.sap_concur_service import (
    SAPConcurEmployeeService,
)
from app.features.paycor_integration.services.paycor_employee_service import (
    PaycorService,
    PaycorServiceError,
)



ADDRESS_UPDATE_FIELDS = frozenset(
    {
        "country",
        "name2",
        "name3",
        "name5",
        "postaldistrict",
        "zipcode",
    }
)

FIXED_WORKING_TIME_UPDATE_FIELDS = frozenset(
    {
        "fixedworkingtimemonday",
        "fixedworkingtimetuesday",
        "fixedworkingtimewednesday",
        "fixedworkingtimethursday",
        "fixedworkingtimefriday",
        "fixedworkingtimesaturday",
        "fixedworkingtimesunday",
    }
)

PAYCOR_FLSA_TO_MACONOMY_EMPLOYEE_TYPE = {
    "salaryexempt": "salary_exempt",
    "salarynonexempt": "salary_non-exempt",
    "hourlynonexempt": "hourly_non-exempt",
    "subcontractor": "subcontractor",
}

PAYCOR_SKILL_LEVEL_ALIASES = {
    "admin": "ics",
}


# Employee update fields may be omitted and retried.

SKIPPABLE_MACONOMY_UPDATE_FIELDS = frozenset(
    {
        "dateemployed",
        "electronicmailaddress",
        "entityname",
        "firstname",
        "lastname",
        "middlename",
        "name1",
        "personaltitle",
        "position",
        "employeetype",
        "remark5",
        "specification4name",
        "superioremployee",
        "absenceapprover",
        "text10",
    }
) | ADDRESS_UPDATE_FIELDS | FIXED_WORKING_TIME_UPDATE_FIELDS


class PaycorEmployeeSyncServiceError(Exception):
    """Raised when Paycor synchronization cannot start."""


class PaycorEmployeeSyncService:
    def __init__(self) -> None:
        self.paycor_service = PaycorService()
        self.maconomy_service = (
            MaconomyEmployeeService()
        )
        self.vendor_service = MaconomyVendorService()
        self.spec5_service = MaconomySpecification5Service()
        self.purpose_service = MaconomyPurposeService()
        self.sap_concur_service = SAPConcurEmployeeService()

    async def sync_recent_hires(
        self,
        session: AsyncSession,
    ) -> list[dict[str, Any]]:
        """Synchronize recently hired Paycor employees."""

        try:
            (
                raw_employees,
                departments,
                person_details_by_id,
                annual_hours_by_employee_id,
            ) = (
                await self.paycor_service
                .get_all_employee_data()
            )

        except PaycorServiceError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Unable to retrieve employees from Paycor"
            ) from exc

        departments_by_id = (
            self._build_department_lookup(
                departments
            )
        )

        valid_hire_dates = (
            self._recent_hire_dates()
        )

        employees_to_process = [
            employee
            for employee in raw_employees
            if self._get_hire_date(employee)
            in valid_hire_dates
        ]

        if not employees_to_process:
            return []

        (
            entities_by_description,
            active_entities_by_code,
            specification4_by_description,
            country_lookups,
            employee_types_by_description,
            job_price_groups_by_description,
        ) = await (
            self._load_maconomy_employee_reference_lookups()
        )

        maconomy_employee_numbers = (
            await self
            ._load_maconomy_employee_numbers()
        )

        employees_to_create = [
            employee
            for employee in employees_to_process
            if self._normalize_employee_number(
                employee.get("employeeNumber")
            )
            not in maconomy_employee_numbers
        ]
        custom_fields_by_employee_id = await (
            self.paycor_service
            .get_creation_custom_fields_by_employee_ids(
                [
                    str(employee.get("id"))
                    for employee in employees_to_create
                    if employee.get("id") is not None
                ]
            )
        )

        results: list[dict[str, Any]] = []

        for raw_employee in employees_to_process:
            integration_log_service.record_legal_entity(
                raw_employee.get("legalEntityId")
                or (
                    raw_employee["legalEntity"].get("id")
                    if isinstance(raw_employee.get("legalEntity"), dict)
                    else None
                )
            )
            try:
                enriched_raw_employee = (
                    self.paycor_service
                    .enrich_employee_with_person(
                        raw_employee,
                        person_details_by_id=(
                            person_details_by_id
                        ),
                    )
                )
                enriched_raw_employee = (
                    self.paycor_service
                    .enrich_employee_with_annual_hours(
                        enriched_raw_employee,
                        annual_hours_by_employee_id=(
                            annual_hours_by_employee_id
                        ),
                    )
                )
                enriched_raw_employee = (
                    self.paycor_service
                    .enrich_employee_with_custom_fields(
                        enriched_raw_employee,
                        custom_fields_by_employee_id=(
                            custom_fields_by_employee_id
                        ),
                    )
                )
                employee = map_paycor_employee(
                    enriched_raw_employee,
                    departments_by_id=(
                        departments_by_id
                    ),
                )
                employee = self._apply_employee_address(
                    employee,
                    country_lookups=country_lookups,
                    required=True,
                )
                employee = self._apply_employee_working_time(
                    employee
                )
                employee = (
                    self._resolve_maconomy_employee_references(
                        employee,
                        entities_by_description=(
                            entities_by_description
                        ),
                        active_entities_by_code=(
                            active_entities_by_code
                        ),
                        specification4_by_description=(
                            specification4_by_description
                        ),
                        employee_types_by_description=(
                            employee_types_by_description
                        ),
                        job_price_groups_by_description=(
                            job_price_groups_by_description
                        ),
                    )
                )

            except Exception as exc:
                await session.rollback()

                message = str(exc)

                await (
                    self._save_unexpected_failure_log(
                        session,
                        raw_employee,
                        message,
                    )
                )

                results.append(
                    self._failure_result(
                        raw_employee,
                        message,
                    )
                )

                continue

            result = (
                await self._sync_mapped_employee(
                    session,
                    employee,
                    maconomy_employee_numbers=(
                        maconomy_employee_numbers
                    ),
                )
            )

            results.append(result)

        return results

    async def sync_employee_by_number(
        self,
        session: AsyncSession,
        *,
        paycor_employee_number: str,
    ) -> dict[str, Any]:
        """Manually synchronize one Paycor employee."""

        try:
            employee = (
                await self.paycor_service
                .get_employee_by_number(
                    paycor_employee_number
                )
            )

        except PaycorServiceError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Unable to retrieve the employee "
                "from Paycor"
            ) from exc

        if employee is None:
            raise PaycorEmployeeSyncServiceError(
                "Paycor employee was not found"
            )

        integration_log_service.record_legal_entity(employee.get("legalEntityId"))

        (
            entities_by_description,
            active_entities_by_code,
            specification4_by_description,
            country_lookups,
            employee_types_by_description,
            job_price_groups_by_description,
        ) = await (
            self._load_maconomy_employee_reference_lookups()
        )
        try:
            employee = self._apply_employee_address(
                employee,
                country_lookups=country_lookups,
                required=True,
            )
        except EmployeeAddressMappingError as exc:
            await session.rollback()
            message = str(exc)
            await self._save_unexpected_failure_log(
                session,
                employee,
                message,
            )
            return self._failure_result(
                employee,
                message,
            )
        employee = self._apply_employee_working_time(
            employee
        )

        maconomy_employee_numbers = (
            await self
            ._load_maconomy_employee_numbers()
        )

        employee_number = self._require_employee_number(
            employee.get("employeeNumber")
        )

        if employee_number not in maconomy_employee_numbers:
            custom_fields_by_employee_id = await (
                self.paycor_service
                .get_creation_custom_fields_by_employee_ids(
                    [str(employee.get("paycorEmployeeId"))]
                )
            )
            employee = (
                self.paycor_service
                .enrich_employee_with_custom_fields(
                    employee,
                    custom_fields_by_employee_id=(
                        custom_fields_by_employee_id
                    ),
                )
            )

        employee = self._resolve_maconomy_employee_references(
            employee,
            entities_by_description=entities_by_description,
            active_entities_by_code=active_entities_by_code,
            specification4_by_description=specification4_by_description,
            employee_types_by_description=employee_types_by_description,
            job_price_groups_by_description=job_price_groups_by_description,
        )

        return await self._sync_mapped_employee(
            session,
            employee,
            maconomy_employee_numbers=(
                maconomy_employee_numbers
            ),
        )

    async def update_employee_by_number(
        self,
        session: AsyncSession,
        *,
        paycor_employee_number: str,
    ) -> dict[str, Any]:
        """Update one mapped Maconomy employee."""

        try:
            employee = (
                await self.paycor_service
                .get_employee_by_number(
                    paycor_employee_number
                )
            )

        except PaycorServiceError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Unable to retrieve the employee "
                "from Paycor"
            ) from exc

        if employee is None:
            raise PaycorEmployeeSyncServiceError(
                "Paycor employee was not found"
            )

        integration_log_service.record_legal_entity(employee.get("legalEntityId"))

        (
            entities_by_description,
            active_entities_by_code,
            specification4_by_description,
            country_lookups,
            employee_types_by_description,
            job_price_groups_by_description,
        ) = await (
            self._load_maconomy_employee_reference_lookups()
        )
        employee = (
            self._resolve_maconomy_employee_references(
                employee,
                entities_by_description=(
                    entities_by_description
                ),
                active_entities_by_code=(
                    active_entities_by_code
                ),
                specification4_by_description=(
                    specification4_by_description
                ),
                employee_types_by_description=(
                    employee_types_by_description
                ),
                job_price_groups_by_description=(
                    job_price_groups_by_description
                ),
            )
        )
        employee = self._apply_employee_address(
            employee,
            country_lookups=country_lookups,
            required=False,
        )
        employee = self._apply_employee_working_time(
            employee
        )

        paycor_employee_number = (
            self._require_employee_number(
                employee.get("employeeNumber")
            )
        )

        maconomy_employee_numbers = await (
            self._load_maconomy_employee_numbers()
        )

        maconomy_employee_number = (
            paycor_employee_number
            if paycor_employee_number
            in maconomy_employee_numbers
            else None
        )

        if maconomy_employee_number is None:
            paycor_employee_uuid = self._parse_uuid(
                employee.get("paycorEmployeeId"),
                "employee ID",
            )

            legal_entity_id = (
                self._parse_legal_entity_id(
                    employee.get("legalEntityId")
                )
            )

            message = (
                "Employee does not exist in Maconomy; "
                "update skipped"
            )
            message = self._add_mapping_error_notes(
                message,
                employee,
            )

            await self._write_log(
                session,
                mapping_id=None,
                paycor_employee_id=(
                    paycor_employee_uuid
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.SUCCESS,
                action=IntegrationAction.UPDATE,
                message=message,
            )

            return self._result(
                paycor_employee_uuid,
                paycor_employee_number,
                "SKIPPED",
                None,
                message,
            )

        manager_employee_number = (
            self._normalize_employee_number(
                employee.get(
                    "managerEmployeeNumber"
                )
            )
        )

        manager_maconomy_employee_number = (
            manager_employee_number
            if manager_employee_number
            in maconomy_employee_numbers
            else None
        )

        if manager_maconomy_employee_number is None:
            employee["managerEmployeeNumber"] = None
        else:
            employee["managerEmployeeNumber"] = (
                manager_maconomy_employee_number
            )

        # Maconomy decides whether the employee exists. The mapping is
        # created or repaired only for tracking the established match.
        await self._reconcile_existing_employee_mapping(
            session,
            employee,
            maconomy_employee_number=(
                maconomy_employee_number
            ),
        )

        return await self._update_one_employee(
            session,
            employee,
        )

    async def sync_updated_employees(
        self,
        session: AsyncSession,
    ) -> dict[str, Any]:
        """Synchronize updates for active Paycor employees
        that already exist in Maconomy.
        """

        await get_active_service(
            session,
            IntegrationServiceIdentifier
            .PAYCOR_SYNC_EMPLOYEES,
        )

        try:
            (
                raw_employees,
                departments,
                person_details_by_id,
                annual_hours_by_employee_id,
            ) = await self.paycor_service.get_all_employee_data()

        except PaycorServiceError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Unable to retrieve employees from Paycor"
            ) from exc

        maconomy_employee_numbers = await (
            self._load_maconomy_employee_numbers()
        )

        (
            entities_by_description,
            active_entities_by_code,
            specification4_by_description,
            country_lookups,
            employee_types_by_description,
            job_price_groups_by_description,
        ) = await (
            self._load_maconomy_employee_reference_lookups()
        )

        departments_by_id = (
            self._build_department_lookup(
                departments
            )
        )

        results: list[dict[str, Any]] = []

        for raw_employee in raw_employees:
            # Copy these values before mapping. Therefore,
            # mapping failures still return the employee number.
            paycor_employee_number = (
                self._normalize_employee_number(
                    raw_employee.get(
                        "employeeNumber"
                    )
                )
            )

            # Update only employees that already exist in
            # Maconomy.
            if (
                paycor_employee_number is None
                or paycor_employee_number
                not in maconomy_employee_numbers
            ):
                continue

            integration_log_service.record_legal_entity(
                raw_employee.get("legalEntityId")
                or (
                    raw_employee["legalEntity"].get("id")
                    if isinstance(raw_employee.get("legalEntity"), dict)
                    else None
                )
            )

            maconomy_employee_number: str | None = (
                paycor_employee_number
            )

            employee_id_value = raw_employee.get("id")

            if employee_id_value is None:
                employee_id_value = (
                    raw_employee.get(
                        "paycorEmployeeId"
                    )
                )

            try:
                paycor_employee_id = uuid.UUID(
                    str(employee_id_value)
                )

            except (TypeError, ValueError):
                # Paycor UUID is essential. There is no valid
                # UUID available for the response or log.
                continue

            mapping_id: uuid.UUID | None = None
            legal_entity_id: int | None = None

            try:
                # Extract legal entity before the main mapping
                # so failures in another field can still be
                # recorded in the integration log.
                legal_entity_value = (
                    raw_employee.get(
                        "legalEntityId"
                    )
                )

                if legal_entity_value is None:
                    legal_entity_data = (
                        raw_employee.get(
                            "legalEntity"
                        )
                    )

                    if isinstance(
                        legal_entity_data,
                        dict,
                    ):
                        legal_entity_value = (
                            legal_entity_data.get(
                                "id"
                            )
                        )

                legal_entity_id = (
                    self._parse_legal_entity_id(
                        legal_entity_value
                    )
                )

                enriched_raw_employee = (
                    self.paycor_service
                    .enrich_employee_with_person(
                        raw_employee,
                        person_details_by_id=(
                            person_details_by_id
                        ),
                    )
                )
                enriched_raw_employee = (
                    self.paycor_service
                    .enrich_employee_with_annual_hours(
                        enriched_raw_employee,
                        annual_hours_by_employee_id=(
                            annual_hours_by_employee_id
                        ),
                    )
                )
                employee = map_paycor_employee(
                    enriched_raw_employee,
                    departments_by_id=(
                        departments_by_id
                    ),
                )
                employee = self._apply_employee_address(
                    employee,
                    country_lookups=country_lookups,
                    required=False,
                )
                employee = self._apply_employee_working_time(
                    employee
                )
                employee = (
                    self._resolve_maconomy_employee_references(
                        employee,
                        entities_by_description=(
                            entities_by_description
                        ),
                        active_entities_by_code=(
                            active_entities_by_code
                        ),
                        specification4_by_description=(
                            specification4_by_description
                        ),
                        employee_types_by_description=(
                            employee_types_by_description
                        ),
                        job_price_groups_by_description=(
                            job_price_groups_by_description
                        ),
                    )
                )

                mapped_employee_number = (
                    self._require_employee_number(
                        employee.get(
                            "employeeNumber"
                        )
                    )
                )

                if (
                    mapped_employee_number
                    != paycor_employee_number
                ):
                    raise ValueError(
                        "Mapped Paycor employee number "
                        "does not match the source employee "
                        "number"
                    )

                # Send the manager only when that manager
                # already exists in Maconomy.
                manager_employee_number = (
                    self._normalize_employee_number(
                        employee.get(
                            "managerEmployeeNumber"
                        )
                    )
                )

                manager_maconomy_employee_number = (
                    manager_employee_number
                    if manager_employee_number
                    in maconomy_employee_numbers
                    else None
                )

                if manager_maconomy_employee_number is None:
                    employee[
                        "managerEmployeeNumber"
                    ] = None
                else:
                    employee[
                        "managerEmployeeNumber"
                    ] = manager_maconomy_employee_number

                # Create or recover the local mapping for
                # migrated employees already in Maconomy.
                mapping = await (
                    self._reconcile_existing_employee_mapping(
                        session,
                        employee,
                        maconomy_employee_number=(
                            maconomy_employee_number
                        ),
                    )
                )

                # Copy the ID before any possible rollback.
                mapping_id = mapping.id

                # Run the update flow for this employee.
                result = await self._update_one_employee(
                    session,
                    employee,
                )

            except Exception as exc:
                await session.rollback()

                message = str(exc)

                # Log the failure only when the required legal
                # entity ID was successfully extracted.
                if legal_entity_id is not None:
                    await self._write_log(
                        session,
                        mapping_id=mapping_id,
                        paycor_employee_id=(
                            paycor_employee_id
                        ),
                        paycor_employee_number=(
                            paycor_employee_number
                        ),
                        legal_entity_id=(
                            legal_entity_id
                        ),
                        status=(
                            IntegrationStatus.FAILED
                        ),
                        action=(
                            IntegrationAction.UPDATE
                        ),
                        message=message,
                    )

                result = self._result(
                    paycor_employee_id,
                    paycor_employee_number,
                    "FAILED",
                    maconomy_employee_number,
                    message,
                )

            results.append(result)

        updated_count = sum(
            result.get("status") == "UPDATED"
            for result in results
        )

        skipped_count = sum(
            result.get("status") == "SKIPPED"
            for result in results
        )

        failed_count = sum(
            result.get("status") == "FAILED"
            for result in results
        )

        # Avoid returning every unchanged employee in
        # production. SKIPPED employees remain represented
        # in the summary count.
        actionable_results = [
            result
            for result in results
            if result.get("status")
            in {"UPDATED", "FAILED"}
        ]

        return {
            "totalChecked": len(results),
            "updatedCount": updated_count,
            "skippedCount": skipped_count,
            "failedCount": failed_count,
            "results": actionable_results,
        }

    async def _load_maconomy_employee_reference_lookups(
        self,
    ) -> tuple[
        dict[str, str],
        dict[str, str],
        dict[str, str],
        MaconomyCountryLookups,
        dict[str, str],
        dict[str, str | None],
    ]:
        """Load Maconomy employee reference values once."""

        try:
            return await (
                self.maconomy_service
                .get_employee_reference_lookups()
            )
        except MaconomyEmployeeServiceError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Unable to retrieve Maconomy Entity, "
                "Specification 4, Countries, and Employee "
                "Types, and Job Price Groups reference data"
            ) from exc

    @staticmethod
    def _apply_employee_address(
        employee: dict[str, Any],
        *,
        country_lookups: MaconomyCountryLookups,
        required: bool,
    ) -> dict[str, Any]:
        resolved_employee = dict(employee)

        try:
            resolved_employee["maconomyAddress"] = (
                map_paycor_primary_address(
                    employee,
                    us_states_by_name=(
                        country_lookups.us_states_by_name
                    ),
                    non_us_countries_by_alias=(
                        country_lookups
                        .non_us_countries_by_alias
                    ),
                )
            )
            resolved_employee.pop(
                "addressMappingError",
                None,
            )

        except EmployeeAddressMappingError as exc:
            if required:
                raise

            resolved_employee.pop("maconomyAddress", None)
            resolved_employee["addressMappingError"] = str(exc)

        return resolved_employee

    @staticmethod
    def _apply_employee_working_time(
        employee: dict[str, Any],
    ) -> dict[str, Any]:
        resolved_employee = dict(employee)

        try:
            resolved_employee[
                "maconomyFixedWorkingTime"
            ] = map_annual_hours_to_fixed_working_time(
                employee
            )
            resolved_employee.pop(
                "workingTimeMappingError",
                None,
            )

        except EmployeeAnnualHoursMappingError as exc:
            resolved_employee.pop(
                "maconomyFixedWorkingTime",
                None,
            )
            resolved_employee[
                "workingTimeMappingError"
            ] = str(exc)

        return resolved_employee

    @classmethod
    def _resolve_maconomy_employee_references(
        cls,
        employee: dict[str, Any],
        *,
        entities_by_description: dict[str, str],
        active_entities_by_code: dict[str, str],
        specification4_by_description: dict[str, str],
        employee_types_by_description: dict[str, str],
        job_price_groups_by_description: dict[str, str | None],
    ) -> dict[str, Any]:
        resolved_employee = dict(employee)

        try:
            entity_code = resolve_department_entity(
                employee.get("departmentNumber"),
                active_entities_by_code=(
                    active_entities_by_code
                ),
                entities_by_description=(
                    entities_by_description
                ),
            )
        except ValueError as exc:
            raise PaycorEmployeeSyncServiceError(
                str(exc)
            ) from exc

        resolved_employee[
            "maconomyEntityName"
        ] = entity_code

        work_location_name = (
            cls._normalize_reference_description(
                employee.get("workLocationName")
            )
        )

        if work_location_name is None:
            raise PaycorEmployeeSyncServiceError(
                "Paycor work location is required for "
                "Maconomy Specification 4 mapping"
            )

        specification4_code = (
            specification4_by_description.get(
                cls._reference_lookup_key(
                    work_location_name
                )
            )
        )

        if specification4_code is None:
            raise PaycorEmployeeSyncServiceError(
                "No active Maconomy Specification 4 "
                "matches Paycor work location "
                f"{work_location_name!r}"
            )

        resolved_employee[
            "maconomySpecification4Name"
        ] = specification4_code

        skill_level = cls._normalize_reference_description(
            employee.get("skillLevel")
        )
        if skill_level is None:
            resolved_employee.pop("maconomyJobPriceGroupNumber", None)
        else:
            key = cls._reference_lookup_key(skill_level)
            group_description = PAYCOR_SKILL_LEVEL_ALIASES.get(key, key)
            if group_description not in job_price_groups_by_description:
                raise PaycorEmployeeSyncServiceError(
                    f"No Maconomy Job Price Group matches Paycor skill level {skill_level!r}"
                )
            group_number = job_price_groups_by_description[group_description]
            if group_number is None:
                raise PaycorEmployeeSyncServiceError(
                    f"Ambiguous Maconomy Job Price Group for Paycor skill level {skill_level!r}"
                )
            resolved_employee["maconomyJobPriceGroupNumber"] = group_number

        flsa = cls._normalize_reference_description(
            employee.get("flsa")
        )

        if flsa is None:
            resolved_employee.pop(
                "maconomyEmployeeType",
                None,
            )
            resolved_employee.pop(
                "employeeTypeMappingError",
                None,
            )
        else:
            target_employee_type = (
                PAYCOR_FLSA_TO_MACONOMY_EMPLOYEE_TYPE.get(
                    cls._reference_lookup_key(flsa)
                )
            )

            employee_type = (
                employee_types_by_description.get(
                    target_employee_type
                )
                if target_employee_type is not None
                else None
            )

            if employee_type is None:
                resolved_employee.pop(
                    "maconomyEmployeeType",
                    None,
                )
                resolved_employee[
                    "employeeTypeMappingError"
                ] = (
                    "No confirmed active Maconomy Employee Type "
                    f"mapping matches Paycor FLSA value {flsa!r}"
                )
            else:
                resolved_employee[
                    "maconomyEmployeeType"
                ] = employee_type
                resolved_employee.pop(
                    "employeeTypeMappingError",
                    None,
                )

        return resolved_employee

    @staticmethod
    def _normalize_reference_description(
        value: Any,
    ) -> str | None:
        if value is None:
            return None

        normalized_value = " ".join(
            str(value).split()
        )
        return normalized_value or None

    @staticmethod
    def _reference_lookup_key(value: str) -> str:
        return " ".join(value.split()).casefold()

    async def _load_maconomy_employee_numbers(
        self,
    ) -> set[str]:
        """Load existing Maconomy employee numbers once."""

        try:
            employee_numbers = await (
                self.maconomy_service
                .get_all_employee_numbers()
            )

        except MaconomyEmployeeServiceError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Unable to retrieve existing "
                "employees from Maconomy"
            ) from exc

        return {
            normalized_number
            for employee_number in employee_numbers
            if (
                normalized_number
                := self._normalize_employee_number(
                    employee_number
                )
            )
        }

    async def _sync_mapped_employee(
        self,
        session: AsyncSession,
        employee: dict[str, Any],
        *,
        maconomy_employee_numbers: set[str],
    ) -> dict[str, Any]:
        with integration_log_service.employee_attempt():
            return await self._sync_mapped_employee_attempt(
                session,
                employee,
                maconomy_employee_numbers=maconomy_employee_numbers,
            )

    async def _sync_mapped_employee_attempt(
        self,
        session: AsyncSession,
        employee: dict[str, Any],
        *,
        maconomy_employee_numbers: set[str],
    ) -> dict[str, Any]:
        try:
            return await self._sync_one_employee(
                session,
                employee,
                maconomy_employee_numbers=(
                    maconomy_employee_numbers
                ),
            )

        except Exception as exc:
            await session.rollback()

            message = self._add_mapping_error_notes(
                str(exc),
                employee,
            )

            await (
                self._save_unexpected_failure_log(
                    session,
                    employee,
                    message,
                )
            )

            return self._failure_result(
                employee,
                message,
            )

    async def _sync_one_employee(
        self,
        session: AsyncSession,
        employee: dict[str, Any],
        *,
        maconomy_employee_numbers: set[str],
    ) -> dict[str, Any]:
        paycor_employee_id = self._parse_uuid(
            employee.get("paycorEmployeeId"),
            "employee ID",
        )

        legal_entity_id = (
            self._parse_legal_entity_id(
                employee.get("legalEntityId")
            )
        )

        paycor_employee_number = (
            self._require_employee_number(
                employee.get("employeeNumber")
            )
        )

        # Normalize the Maconomy numbers before doing
        # any existence checks.
        normalized_maconomy_numbers = {
            normalized_number
            for employee_number
            in maconomy_employee_numbers
            if (
                normalized_number
                := self._normalize_employee_number(
                    employee_number
                )
            )
        }

        matched_maconomy_employee_number = (
            paycor_employee_number
            if paycor_employee_number
            in normalized_maconomy_numbers
            else None
        )

        mapping = await (
            employee_mapping_service
            .get_mapping_by_paycor_employee(
                session,
                legal_entity_id=legal_entity_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
            )
        )

        # Maconomy is the authority for determining
        # whether this employee number already exists.
        if matched_maconomy_employee_number is not None:
            if mapping is None:
                (
                    mapping,
                    _,
                ) = await (
                    employee_mapping_service
                    .create_pending_mapping(
                        session,
                        legal_entity_id=(
                            legal_entity_id
                        ),
                        paycor_employee_id=(
                            paycor_employee_id
                        ),
                        paycor_employee_number=(
                            paycor_employee_number
                        ),
                    )
                )

            mapping = await (
                employee_mapping_service
                .complete_mapping(
                    session,
                    mapping,
                    paycor_employee_number=(
                        paycor_employee_number
                    ),
                    maconomy_employee_number=(
                        matched_maconomy_employee_number
                    ),
                )
            )

            await (
                employee_mapping_service
                .store_user_creation_source(
                    session,
                    mapping,
                    paycor_user_type=employee.get(
                        "userType"
                    ),
                    paycor_termination_date=(
                        self._parse_termination_date(
                            employee.get(
                                "terminationDate"
                            )
                        )
                    ),
                )
            )

            message = (
                "Employee already exists in Maconomy; "
                "mapping reconciled and creation skipped"
            )

            mapping.is_emp_vendor_created = (
                EmpVendorCreationStatus.SKIPPED
            )
            if mapping.is_spec5_created != Spec5CreationStatus.SUCCESS:
                mapping.is_spec5_created = Spec5CreationStatus.SKIPPED
            if mapping.is_purpose_created != PurposeCreationStatus.SUCCESS:
                mapping.is_purpose_created = PurposeCreationStatus.SKIPPED
            mapping.is_sap_concur_created = (
                SAPConcurUserCreationStatus.SKIPPED
            )

            if (
                mapping.employee_dimensions_assignment_status
                != EmployeeDimensionsAssignmentStatus.SUCCESS
                and mapping.is_spec5_created == Spec5CreationStatus.SUCCESS
                and mapping.is_purpose_created == PurposeCreationStatus.SUCCESS
            ):
                assignment_message = await self._assign_employee_dimensions(
                    session,
                    mapping=mapping,
                    employee_number=matched_maconomy_employee_number,
                    paycor_employee_id=paycor_employee_id,
                    paycor_employee_number=paycor_employee_number,
                    legal_entity_id=legal_entity_id,
                )
                if assignment_message:
                    message = f"{message}; {assignment_message}"

            await self._write_log(
                session,
                mapping_id=mapping.id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.SUCCESS,
                message=message,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "SKIPPED",
                matched_maconomy_employee_number,
                message,
            )

        # The employee does not exist in Maconomy.
        # Reuse a mapping that existed before this call,
        # even if it was previously completed. It will
        # be repaired after successful creation.
        if mapping is None:
            (
                mapping,
                mapping_was_created,
            ) = await (
                employee_mapping_service
                .create_pending_mapping(
                    session,
                    legal_entity_id=legal_entity_id,
                    paycor_employee_id=(
                        paycor_employee_id
                    ),
                    paycor_employee_number=(
                        paycor_employee_number
                    ),
                )
            )

            # If this method did not create the mapping,
            # another synchronization run may currently
            # own it.
            if not mapping_was_created:
                concurrent_maconomy_number = (
                    self._normalize_employee_number(
                        mapping.maconomy_employee_number
                    )
                )

                if concurrent_maconomy_number is not None:
                    message = (
                        "Employee was mapped by another "
                        "synchronization run; creation "
                        "skipped"
                    )

                    mapping.is_emp_vendor_created = (
                        EmpVendorCreationStatus.SKIPPED
                    )
                    mapping.is_spec5_created = (
                        Spec5CreationStatus.SKIPPED
                    )
                    mapping.is_purpose_created = (
                        PurposeCreationStatus.SKIPPED
                    )
                    mapping.is_sap_concur_created = (
                        SAPConcurUserCreationStatus.SKIPPED
                    )

                    await self._write_log(
                        session,
                        mapping_id=mapping.id,
                        paycor_employee_id=(
                            paycor_employee_id
                        ),
                        paycor_employee_number=(
                            paycor_employee_number
                        ),
                        legal_entity_id=legal_entity_id,
                        status=IntegrationStatus.SUCCESS,
                        message=message,
                    )

                    return self._result(
                        paycor_employee_id,
                        paycor_employee_number,
                        "SKIPPED",
                        concurrent_maconomy_number,
                        message,
                    )

                message = (
                    "Another synchronization run has a "
                    "pending mapping; creation skipped"
                )

                await self._write_log(
                    session,
                    mapping_id=mapping.id,
                    paycor_employee_id=(
                        paycor_employee_id
                    ),
                    paycor_employee_number=(
                        paycor_employee_number
                    ),
                    legal_entity_id=legal_entity_id,
                    status=IntegrationStatus.FAILED,
                    message=message,
                )

                return self._result(
                    paycor_employee_id,
                    paycor_employee_number,
                    "FAILED",
                    None,
                    message,
                )

        mapping_id = mapping.id

        employee_to_create = dict(employee)

        manager_employee_number = (
            self._normalize_employee_number(
                employee.get(
                    "managerEmployeeNumber"
                )
            )
        )

        skipped_manager_employee_number: (
            str | None
        ) = None

        skipped_specification4_name: (
            str | None
        ) = None

        omitted_department_name: str | None = None

        manager_maconomy_employee_number = (
            manager_employee_number
            if manager_employee_number
            in normalized_maconomy_numbers
            else None
        )

        # The manager's employee number must already exist
        # in Maconomy.
        if manager_maconomy_employee_number is None:
            employee_to_create[
                "managerEmployeeNumber"
            ] = None

            if manager_employee_number is not None:
                skipped_manager_employee_number = (
                    manager_employee_number
                )
        else:
            employee_to_create[
                "managerEmployeeNumber"
            ] = manager_maconomy_employee_number

        try:
            # A maximum of three attempts supports:
            # 1. Original request
            # 2. Retry without Specification 4
            # 3. Retry without department/Entity
            for _ in range(3):
                try:
                    created_employee = await (
                        self.maconomy_service
                        .create_employee(
                            employee_to_create
                        )
                    )

                    break

                except MaconomyEmployeeServiceError as exc:
                    error_message = str(exc)
                    normalized_error = (
                        error_message.lower()
                    )

                    invalid_specification4 = (
                        "http 422"
                        in normalized_error
                        and (
                            "specification 4"
                            in normalized_error
                            or "specification4name"
                            in normalized_error
                        )
                        and "does not exist"
                        in normalized_error
                        and employee_to_create.get(
                            "maconomySpecification4Name"
                        )
                    )

                    if invalid_specification4:
                        skipped_specification4_name = (
                            str(
                                employee_to_create.pop(
                                    "maconomySpecification4Name"
                                )
                            ).strip()
                        )

                        continue

                    invalid_entity = (
                        self
                        ._is_missing_maconomy_entity_error(
                            exc
                        )
                        and employee_to_create.get(
                            "maconomyEntityName"
                        )
                    )

                    if invalid_entity:
                        omitted_department_name = str(
                            employee_to_create.pop(
                                "maconomyEntityName"
                            )
                        ).strip()

                        continue

                    raise

            else:
                raise MaconomyEmployeeServiceError(
                    "Maconomy employee creation "
                    "exceeded the optional-field "
                    "retry limit"
                )

            maconomy_employee_number = (
                self._get_maconomy_number(
                    created_employee
                )
            )

            if (
                maconomy_employee_number
                != paycor_employee_number
            ):
                raise ValueError(
                    "Maconomy returned a different "
                    "employee number than the Paycor "
                    "employee number"
                )

            # Update both the caller's set and our
            # normalized local set.
            maconomy_employee_numbers.add(
                maconomy_employee_number
            )

            normalized_maconomy_numbers.add(
                maconomy_employee_number
            )

            # Complete or repair the existing mapping only
            # after Maconomy creation succeeds.
            mapping = await (
                employee_mapping_service
                .complete_mapping(
                    session,
                    mapping,
                    paycor_employee_number=(
                        paycor_employee_number
                    ),
                    maconomy_employee_number=(
                        maconomy_employee_number
                    ),
                )
            )

            await (
                employee_mapping_service
                .store_user_creation_source(
                    session,
                    mapping,
                    paycor_user_type=employee.get(
                        "userType"
                    ),
                    paycor_termination_date=(
                        self._parse_termination_date(
                            employee.get(
                                "terminationDate"
                            )
                        )
                    ),
                )
            )

        except (
            MaconomyEmployeeServiceError,
            ValueError,
        ) as exc:
            await session.rollback()

            message = str(exc)

            await self._write_log(
                session,
                mapping_id=mapping_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                message=message,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "FAILED",
                None,
                message,
            )

        message_notes: list[str] = []

        working_time_error = employee_to_create.get(
            "workingTimeMappingError"
        )

        if (
            isinstance(working_time_error, str)
            and working_time_error.strip()
        ):
            message_notes.append(
                "Fixed working time was omitted: "
                f"{working_time_error.strip()}"
            )

        custom_fields_error = employee_to_create.get(
            "customFieldsError"
        )

        if (
            isinstance(custom_fields_error, str)
            and custom_fields_error.strip()
        ):
            message_notes.append(
                "Employee custom-field warning: "
                f"{custom_fields_error.strip()}"
            )

        employee_type_error = employee_to_create.get(
            "employeeTypeMappingError"
        )

        if (
            isinstance(employee_type_error, str)
            and employee_type_error.strip()
        ):
            message_notes.append(
                "Employee Type was omitted: "
                f"{employee_type_error.strip()}"
            )

        # Employee vendor creation (Req FR-1..FR-8). Runs only for
        # freshly created employees; a vendor failure must never
        # fail the already-created employee record.
        vendor_number = f"E-{maconomy_employee_number}"
        vendor_employee_name = str(
            created_employee.get("name1") or ""
        ).strip()

        if not vendor_employee_name:
            vendor_employee_name = " ".join(
                part
                for part in (
                    str(created_employee.get("firstname") or "").strip(),
                    str(created_employee.get("middlename") or "").strip(),
                    str(created_employee.get("lastname") or "").strip(),
                )
                if part
            )

        try:
            created_vendor = (
                await self.vendor_service.create_employee_vendor(
                    employee_number=maconomy_employee_number,
                    employee_name=vendor_employee_name,
                    employee_data=created_employee,
                )
            )

        except Exception as exc:  # deliberate: FR-8 — never fail employee
            vendor_failure_message = (
                f"Employee vendor creation failed for "
                f"{vendor_number}: {exc}"
            )
            message_notes.append(vendor_failure_message)

            mapping.is_emp_vendor_created = (
                EmpVendorCreationStatus.FAILURE
            )

            await self._write_log(
                session,
                mapping_id=mapping_id,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                action=IntegrationAction.CREATE,
                message=vendor_failure_message,
                step="vendor",
            )

        else:
            mapping.is_emp_vendor_created = (
                EmpVendorCreationStatus.SUCCESS
            )
            mapping.maconomy_emp_vendor_number = (
                str(
                    created_vendor.get("vendornumber")
                    or ""
                ).strip()
                or None
            )
            message_notes.append(
                f"Employee vendor {vendor_number} created"
            )

        # Specification 5 creation. Runs only for freshly created
        # employees; a failure must never fail the already-created employee record.
        emp_lastname = str(created_employee.get("lastname") or "").strip()
        emp_firstname = str(created_employee.get("firstname") or "").strip()

        if emp_lastname and emp_firstname:
            spec5_description = f"{emp_lastname}, {emp_firstname}"
        else:
            spec5_description = vendor_employee_name

        try:
            created_spec5 = (
                await self.spec5_service.create_specification5(
                    employee_number=maconomy_employee_number,
                    description=spec5_description,
                )
            )

            if (
                str(created_spec5.get("specification5name") or "").strip()
                != maconomy_employee_number
            ):
                raise ValueError(
                    "Specification 5 creation returned a different name "
                    f"for Employee {maconomy_employee_number}"
                )

            await Specification5LogService.record_specification5_result(
                session,
                mapping=mapping,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=Spec5CreationStatus.SUCCESS,
                spec5_name=maconomy_employee_number,
            )
            message_notes.append(
                f"Specification 5 '{maconomy_employee_number}' created"
            )

        except Exception as exc:  # Deliberate: never fail employee record
            spec5_failure_message = (
                f"Specification 5 creation failed for "
                f"{maconomy_employee_number}: {exc}"
            )
            message_notes.append(spec5_failure_message)

            await Specification5LogService.record_specification5_result(
                session,
                mapping=mapping,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=Spec5CreationStatus.FAILURE,
                error_message=spec5_failure_message,
            )

        # Purpose creation. Runs only for freshly created
        # employees; a failure must never fail the already-created employee record.
        purpose_description = spec5_description

        try:
            created_purpose = (
                await self.purpose_service.create_purpose(
                    employee_number=maconomy_employee_number,
                    description=purpose_description,
                )
            )

            if (
                str(created_purpose.get("purposename") or "").strip()
                != maconomy_employee_number
            ):
                raise ValueError(
                    "Purpose creation returned a different name "
                    f"for Employee {maconomy_employee_number}"
                )

            await PurposeLogService.record_purpose_result(
                session,
                mapping=mapping,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=PurposeCreationStatus.SUCCESS,
                purpose_name=maconomy_employee_number,
            )
            message_notes.append(
                f"Purpose '{maconomy_employee_number}' created"
            )

        except Exception as exc:  # Deliberate: never fail employee record
            purpose_failure_message = (
                f"Purpose creation failed for "
                f"{maconomy_employee_number}: {exc}"
            )
            message_notes.append(purpose_failure_message)

            await PurposeLogService.record_purpose_result(
                session,
                mapping=mapping,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=PurposeCreationStatus.FAILURE,
                error_message=purpose_failure_message,
            )

        if (
            mapping.is_spec5_created == Spec5CreationStatus.SUCCESS
            and mapping.is_purpose_created == PurposeCreationStatus.SUCCESS
        ):
            assignment_message = await self._assign_employee_dimensions(
                session,
                mapping=mapping,
                employee_number=maconomy_employee_number,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
            )
            if assignment_message:
                message_notes.append(assignment_message)

        # SAP Concur user creation. Runs only for freshly created
        # employees; a failure must never fail the already-created employee record.
        try:
            concur_result = (
                await self.sap_concur_service.create_employee(
                    created_employee
                )
            )

            # Check if created successfully in the SCIM bulk response
            created_count = int(concur_result.get("created") or 0)
            details = concur_result.get("details") or []
            concur_user_id = None
            if details and isinstance(details[0], dict):
                concur_user_id = details[0].get("id")

            if created_count > 0:
                await SAPConcurEmployeeLogService.record_sap_concur_result(
                    session,
                    mapping=mapping,
                    paycor_employee_id=paycor_employee_id,
                    paycor_employee_number=paycor_employee_number,
                    legal_entity_id=legal_entity_id,
                    status=SAPConcurUserCreationStatus.SUCCESS,
                    sap_concur_user_id=concur_user_id,
                )
            else:
                error_text = "SAP Concur user creation returned no created records"
                if details and isinstance(details[0], dict) and details[0].get("error"):
                    error_text = f"SAP Concur: {details[0]['error']}"

                await SAPConcurEmployeeLogService.record_sap_concur_result(
                    session,
                    mapping=mapping,
                    paycor_employee_id=paycor_employee_id,
                    paycor_employee_number=paycor_employee_number,
                    legal_entity_id=legal_entity_id,
                    status=SAPConcurUserCreationStatus.FAILURE,
                    error_message=error_text,
                )

        except Exception as exc:  # Deliberate: never fail employee record
            concur_failure_message = (
                f"SAP Concur user creation failed for "
                f"{maconomy_employee_number}: {exc}"
            )

            await SAPConcurEmployeeLogService.record_sap_concur_result(
                session,
                mapping=mapping,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=SAPConcurUserCreationStatus.FAILURE,
                error_message=concur_failure_message,
            )

        if omitted_department_name is not None:
            message_notes.append(
                "Paycor department "
                f"'{omitted_department_name}' was "
                "omitted because the matching "
                "Maconomy Entity does not exist"
            )

        if not (
            self.maconomy_service.settings
            .maconomy_send_name_components
        ):
            message_notes.append(
                "firstname, middlename and lastname "
                "were omitted because separate employee "
                "name fields are disabled in Maconomy"
            )

        if (
            skipped_manager_employee_number
            is not None
        ):
            message_notes.append(
                "superior employee and absence approver "
                f"{skipped_manager_employee_number} "
                "were not assigned because the manager does "
                "not exist in Maconomy"
            )

        if skipped_specification4_name is not None:
            message_notes.append(
                "Specification 4 "
                f"'{skipped_specification4_name}' "
                "was not assigned because it does "
                "not exist in Maconomy"
            )

        message = (
            "Maconomy employee created "
            "and mapping saved"
        )

        if message_notes:
            message = (
                f"{message}; "
                f"{'; '.join(message_notes)}"
            )

        await self._write_log(
            session,
            mapping_id=mapping_id,
            paycor_employee_id=(
                paycor_employee_id
            ),
            paycor_employee_number=(
                paycor_employee_number
            ),
            legal_entity_id=legal_entity_id,
            status=IntegrationStatus.SUCCESS,
            message=message,
        )

        return self._result(
            paycor_employee_id,
            paycor_employee_number,
            "CREATED",
            maconomy_employee_number,
            message,
        )

    async def _assign_employee_dimensions(
        self,
        session: AsyncSession,
        *,
        mapping: PaycorEmployeeMappingLog,
        employee_number: str,
        paycor_employee_id: uuid.UUID,
        paycor_employee_number: str,
        legal_entity_id: int,
    ) -> str | None:
        """Assign existing dimensions; retry without creating any records."""

        if (
            mapping.is_spec5_created != Spec5CreationStatus.SUCCESS
            or mapping.is_purpose_created != PurposeCreationStatus.SUCCESS
        ):
            return None

        spec5_name = str(mapping.maconomy_spec5_name or "").strip()
        purpose_name = str(mapping.maconomy_purpose_name or "").strip()
        employee_number = str(employee_number).strip()

        mapping.employee_dimensions_assignment_status = (
            EmployeeDimensionsAssignmentStatus.PENDING
        )
        mapping.employee_dimensions_assignment_error = None
        await session.commit()

        try:
            if (
                not employee_number
                or str(mapping.maconomy_employee_number or "").strip()
                != employee_number
                or spec5_name != employee_number
                or purpose_name != employee_number
            ):
                raise ValueError(
                    "Specification 5 and Purpose names must match "
                    "the mapped Maconomy Employee number"
                )

            await self.maconomy_service.assign_employee_dimensions(
                employee_number=employee_number,
                specification5_name=spec5_name,
                purpose_name=purpose_name,
            )
        except Exception as exc:  # Do not fail the already-created Employee.
            message = (
                f"Dimensions created; failed to update Employee "
                f"{employee_number}: {exc}"
            )
            mapping.employee_dimensions_assignment_status = (
                EmployeeDimensionsAssignmentStatus.FAILED
            )
            mapping.employee_dimensions_assignment_error = str(exc)
            await self._write_log(
                session,
                mapping_id=mapping.id,
                paycor_employee_id=paycor_employee_id,
                paycor_employee_number=paycor_employee_number,
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                action=IntegrationAction.UPDATE,
                message=message,
                step="dimensions",
            )
            return message

        mapping.employee_dimensions_assignment_status = (
            EmployeeDimensionsAssignmentStatus.SUCCESS
        )
        mapping.employee_dimensions_assignment_error = None
        message = (
            f"Dimensions created and updated on Employee "
            f"{employee_number} successfully"
        )
        await self._write_log(
            session,
            mapping_id=mapping.id,
            paycor_employee_id=paycor_employee_id,
            paycor_employee_number=paycor_employee_number,
            legal_entity_id=legal_entity_id,
            status=IntegrationStatus.SUCCESS,
            action=IntegrationAction.UPDATE,
            message=message,
            step="dimensions",
        )
        return message

    async def _reconcile_existing_employee_mapping(
        self,
        session: AsyncSession,
        employee: dict[str, Any],
        *,
        maconomy_employee_number: str,
    ):
        paycor_employee_id = self._parse_uuid(
            employee.get("paycorEmployeeId"),
            "employee ID",
        )

        legal_entity_id = (
            self._parse_legal_entity_id(
                employee.get("legalEntityId")
            )
        )

        paycor_employee_number = (
            self._require_employee_number(
                employee.get("employeeNumber")
            )
        )

        normalized_maconomy_employee_number = (
            self._normalize_employee_number(
                maconomy_employee_number
            )
        )

        if normalized_maconomy_employee_number is None:
            raise ValueError(
                "Maconomy employee number is required"
            )

        mapping = await (
            employee_mapping_service
            .get_mapping_by_paycor_employee(
                session,
                legal_entity_id=legal_entity_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
            )
        )

        if mapping is None:
            mapping, _ = await (
                employee_mapping_service
                .create_pending_mapping(
                    session,
                    legal_entity_id=legal_entity_id,
                    paycor_employee_id=(
                        paycor_employee_id
                    ),
                    paycor_employee_number=(
                        paycor_employee_number
                    ),
                )
            )

        mapped_paycor_number = (
            self._normalize_employee_number(
                mapping.paycor_employee_number
            )
        )

        mapped_maconomy_number = (
            self._normalize_employee_number(
                mapping.maconomy_employee_number
            )
        )

        if (
            mapped_paycor_number is not None
            and mapped_paycor_number
            != paycor_employee_number
        ):
            raise ValueError(
                "Existing mapping contains a different "
                "Paycor employee number"
            )

        if (
            mapped_maconomy_number is not None
            and mapped_maconomy_number
            != normalized_maconomy_employee_number
        ):
            raise ValueError(
                "Existing mapping contains a different "
                "Maconomy employee number"
            )

        if mapped_maconomy_number is None:
            mapping = await (
                employee_mapping_service
                .complete_mapping(
                    session,
                    mapping,
                    paycor_employee_number=(
                        paycor_employee_number
                    ),
                    maconomy_employee_number=(
                        normalized_maconomy_employee_number
                    ),
                )
            )

        return mapping

    async def _update_one_employee(
        self,
        session: AsyncSession,
        employee: dict[str, Any],
    ) -> dict[str, Any]:
        paycor_employee_id = self._parse_uuid(
            employee.get("paycorEmployeeId"),
            "employee ID",
        )

        legal_entity_id = (
            self._parse_legal_entity_id(
                employee.get("legalEntityId")
            )
        )

        paycor_employee_number = (
            self._require_employee_number(
                employee.get("employeeNumber")
            )
        )

        mapping = await (
            employee_mapping_service
            .get_mapping_by_paycor_employee(
                session,
                legal_entity_id=legal_entity_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
            )
        )

        if mapping is None:
            message = (
                "Employee is not mapped; update skipped. "
                "Run employee creation first"
            )

            await self._write_log(
                session,
                mapping_id=None,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.SUCCESS,
                action=IntegrationAction.UPDATE,
                message=message,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "SKIPPED",
                None,
                message,
            )

        mapping_id = mapping.id

        maconomy_employee_number = (
            self._normalize_employee_number(
                mapping.maconomy_employee_number
            )
        )

        mapped_paycor_employee_number = (
            self._normalize_employee_number(
                mapping.paycor_employee_number
            )
        )

        if maconomy_employee_number is None:
            message = (
                "Mapping has no Maconomy employee "
                "number; manual reconciliation is required"
            )

            await self._write_log(
                session,
                mapping_id=mapping_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                action=IntegrationAction.UPDATE,
                message=message,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "FAILED",
                None,
                message,
            )

        if (
            mapped_paycor_employee_number
            != paycor_employee_number
        ):
            message = (
                "Paycor employee number does not match "
                "the local mapping; manual "
                "reconciliation is required"
            )

            await self._write_log(
                session,
                mapping_id=mapping_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                action=IntegrationAction.UPDATE,
                message=message,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "FAILED",
                maconomy_employee_number,
                message,
            )

        mapping = await (
            employee_mapping_service
            .update_termination_date(
                session,
                mapping,
                paycor_termination_date=(
                    self._parse_termination_date(
                        employee.get("terminationDate")
                    )
                ),
            )
        )

        try:
            (
                update_result,
                ignored_fields,
            ) = await (
                self
                ._update_maconomy_employee_with_fallback(
                    employee_number=(
                        maconomy_employee_number
                    ),
                    employee=employee,
                )
            )

        except MaconomyEmployeeServiceError as exc:
            await session.rollback()

            message = self._add_mapping_error_notes(
                str(exc),
                employee,
            )

            await self._write_log(
                session,
                mapping_id=mapping_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    paycor_employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                action=IntegrationAction.UPDATE,
                message=message,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "FAILED",
                maconomy_employee_number,
                message,
            )

        if not update_result["updated"]:
            if ignored_fields:
                message = (
                    "No valid employee field changes "
                    "remained after Maconomy-rejected "
                    "fields were omitted; update skipped"
                )

            else:
                message = (
                    "Employee is already up to date; "
                    "update skipped"
                )

            message = self._add_ignored_fields_note(
                message,
                ignored_fields,
            )
            message = self._add_mapping_error_notes(
                message,
                employee,
            )

            return self._result(
                paycor_employee_id,
                paycor_employee_number,
                "SKIPPED",
                maconomy_employee_number,
                message,
            )

        await (
            employee_mapping_service
            .mark_mapping_updated(
                session,
                mapping,
            )
        )

        changed_fields = ", ".join(
            update_result["changedFields"]
        )

        message = (
            "Maconomy employee updated successfully; "
            f"changed fields: {changed_fields}; "
            "date5 updated"
        )

        message = self._add_ignored_fields_note(
            message,
            ignored_fields,
        )
        message = self._add_mapping_error_notes(
            message,
            employee,
        )

        await self._write_log(
            session,
            mapping_id=mapping_id,
            paycor_employee_id=(
                paycor_employee_id
            ),
            paycor_employee_number=(
                paycor_employee_number
            ),
            legal_entity_id=legal_entity_id,
            status=IntegrationStatus.SUCCESS,
            action=IntegrationAction.UPDATE,
            message=message,
        )

        return self._result(
            paycor_employee_id,
            paycor_employee_number,
            "UPDATED",
            maconomy_employee_number,
            message,
        )

    async def _update_maconomy_employee_with_fallback(
        self,
        *,
        employee_number: str,
        employee: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        """Retry an update after omitting rejected optional fields."""

        excluded_fields: set[str] = set()
        ignored_fields: list[str] = []

        # One original attempt plus one retry for every field that may be
        # safely omitted. The bound prevents accidental infinite retries.
        maximum_attempts = (
            len(SKIPPABLE_MACONOMY_UPDATE_FIELDS)
            + 1
        )

        for _ in range(maximum_attempts):
            try:
                update_result = await (
                    self.maconomy_service
                    .update_employee(
                        employee_number=(
                            employee_number
                        ),
                        paycor_employee_data=employee,
                        excluded_fields=(
                            excluded_fields
                        ),
                    )
                )

                return update_result, ignored_fields

            except MaconomyEmployeeServiceError as exc:
                rejected_field = (
                    self._get_rejected_update_field(
                        exc
                    )
                )

                if (
                    rejected_field is None
                    or rejected_field
                    not in (
                        SKIPPABLE_MACONOMY_UPDATE_FIELDS
                    )
                    or rejected_field
                    in excluded_fields
                ):
                    raise

                fields_to_exclude = (
                    ADDRESS_UPDATE_FIELDS
                    if rejected_field
                    in ADDRESS_UPDATE_FIELDS
                    else (
                        FIXED_WORKING_TIME_UPDATE_FIELDS
                        if rejected_field
                        in FIXED_WORKING_TIME_UPDATE_FIELDS
                        else {rejected_field}
                    )
                )

                for field_name in sorted(
                    fields_to_exclude - excluded_fields
                ):
                    excluded_fields.add(field_name)
                    ignored_fields.append(field_name)

        raise MaconomyEmployeeServiceError(
            "Maconomy employee update exceeded the "
            "optional-field retry limit"
        )

    @staticmethod
    def _get_rejected_update_field(
        exc: MaconomyEmployeeServiceError,
    ) -> str | None:
        """Return the focused field from a Maconomy HTTP 422 error."""

        status_code = getattr(
            exc,
            "status_code",
            None,
        )

        message = str(exc)

        if status_code is None:
            status_match = re.search(
                r"\bHTTP\s+(\d{3})\b",
                message,
                flags=re.IGNORECASE,
            )

            if status_match is None:
                return None

            status_code = int(
                status_match.group(1)
            )

        if status_code != 422:
            return None

        field_name = getattr(
            exc,
            "field_name",
            None,
        )

        if isinstance(field_name, str):
            normalized_field_name = (
                field_name.strip().lower()
            )

            if normalized_field_name:
                return normalized_field_name

        field_match = re.search(
            r'["\']fieldName["\']\s*:\s*'
            r'["\']([^"\']+)["\']',
            message,
            flags=re.IGNORECASE,
        )

        if field_match is None:
            return None

        normalized_field_name = (
            field_match.group(1).strip().lower()
        )

        return normalized_field_name or None

    @staticmethod
    def _add_ignored_fields_note(
        message: str,
        ignored_fields: list[str],
    ) -> str:
        if not ignored_fields:
            return message

        formatted_fields = ", ".join(
            ignored_fields
        )

        return (
            f"{message}; ignored fields: "
            f"{formatted_fields} because Maconomy "
            "rejected their supplied values"
        )

    @staticmethod
    def _add_mapping_error_notes(
        message: str,
        employee: dict[str, Any],
    ) -> str:
        result_message = message
        address_error = employee.get(
            "addressMappingError"
        )

        if isinstance(address_error, str) and address_error.strip():
            result_message = (
                f"{result_message}; address update skipped: "
                f"{address_error.strip()}"
            )

        working_time_error = employee.get(
            "workingTimeMappingError"
        )

        if (
            isinstance(working_time_error, str)
            and working_time_error.strip()
        ):
            result_message = (
                f"{result_message}; fixed working time update "
                f"skipped: {working_time_error.strip()}"
            )

        employee_type_error = employee.get(
            "employeeTypeMappingError"
        )

        if (
            isinstance(employee_type_error, str)
            and employee_type_error.strip()
        ):
            result_message = (
                f"{result_message}; Employee Type update skipped: "
                f"{employee_type_error.strip()}"
            )

        return result_message

    @staticmethod
    async def _write_log(
        session: AsyncSession,
        *,
        mapping_id: uuid.UUID | None,
        paycor_employee_id: uuid.UUID,
        paycor_employee_number: str | None,
        legal_entity_id: int,
        status: IntegrationStatus,
        message: str,
        action: IntegrationAction = (
            IntegrationAction.CREATE
        ),
        step: str = "employee",
    ) -> None:
        await integration_log_service.create_log(
            session,
            mapping_id=mapping_id,
            paycor_employee_id=paycor_employee_id,
            paycor_employee_number=(
                paycor_employee_number
            ),
            legal_entity_id=legal_entity_id,
            status=status,
            action=action,
            message=message,
            step=step,
        )

    @staticmethod
    async def _save_unexpected_failure_log(
        session: AsyncSession,
        employee: dict[str, Any],
        message: str,
    ) -> None:
        employee_id_value = employee.get(
            "paycorEmployeeId"
        )

        if employee_id_value is None:
            employee_id_value = employee.get(
                "id"
            )

        legal_entity_value = employee.get(
            "legalEntityId"
        )

        if legal_entity_value is None:
            legal_entity_data = employee.get(
                "legalEntity"
            )

            if isinstance(
                legal_entity_data,
                dict,
            ):
                legal_entity_value = (
                    legal_entity_data.get("id")
                )

        employee_number = (
            PaycorEmployeeSyncService
            ._normalize_employee_number(
                employee.get("employeeNumber")
            )
        )

        try:
            paycor_employee_id = uuid.UUID(
                str(employee_id_value)
            )

            if isinstance(
                legal_entity_value,
                bool,
            ):
                return

            legal_entity_id = int(
                str(legal_entity_value).strip()
            )

            if legal_entity_id <= 0:
                return

        except (
            AttributeError,
            TypeError,
            ValueError,
        ):
            return

        try:
            mapping = (
                await employee_mapping_service
                .get_mapping_by_paycor_employee(
                    session,
                    legal_entity_id=(
                        legal_entity_id
                    ),
                    paycor_employee_id=(
                        paycor_employee_id
                    ),
                )
            )

            mapping_id = (
                mapping.id
                if mapping is not None
                else None
            )

            await integration_log_service.create_log(
                session,
                mapping_id=mapping_id,
                paycor_employee_id=(
                    paycor_employee_id
                ),
                paycor_employee_number=(
                    employee_number
                ),
                legal_entity_id=legal_entity_id,
                status=IntegrationStatus.FAILED,
                action=IntegrationAction.CREATE,
                message=message,
            )

        except Exception:
            await session.rollback()

    @staticmethod
    def _build_department_lookup(
        departments: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        departments_by_id: dict[
            str,
            dict[str, Any],
        ] = {}

        for department in departments:
            department_id = department.get("id")

            if (
                isinstance(department_id, str)
                and department_id.strip()
            ):
                departments_by_id[
                    department_id.strip()
                ] = department

        return departments_by_id

    @staticmethod
    def _get_hire_date(
        employee: dict[str, Any],
    ) -> date | None:
        employment_date_data = employee.get(
            "employmentDateData"
        )

        if not isinstance(
            employment_date_data,
            dict,
        ):
            return None

        hire_date_value = (
            employment_date_data.get(
                "hireDate"
            )
        )

        if not isinstance(
            hire_date_value,
            str,
        ):
            return None

        try:
            return date.fromisoformat(
                hire_date_value.strip()[:10]
            )

        except ValueError:
            return None

    @staticmethod
    def _recent_hire_dates() -> set[date]:
        today = (
            datetime.now(timezone.utc).date()
        )

        return {
            today,
            today - timedelta(days=1),
        }

    @staticmethod
    def _parse_termination_date(
        value: Any,
    ) -> date | None:
        if value is None:
            return None

        if isinstance(value, datetime):
            return value.date()

        if isinstance(value, date):
            return value

        if not isinstance(value, str) or not value.strip():
            return None

        try:
            return date.fromisoformat(
                value.strip()[:10]
            )

        except ValueError as exc:
            raise PaycorEmployeeSyncServiceError(
                "Paycor termination date is invalid"
            ) from exc

    @staticmethod
    def _parse_uuid(
        value: Any,
        field_name: str,
    ) -> uuid.UUID:
        try:
            return uuid.UUID(str(value))

        except (
            AttributeError,
            TypeError,
            ValueError,
        ) as exc:
            raise PaycorEmployeeSyncServiceError(
                f"Paycor {field_name} must "
                "be a valid UUID"
            ) from exc

    @staticmethod
    def _parse_legal_entity_id(
        value: Any,
    ) -> int:
        if isinstance(value, bool):
            raise PaycorEmployeeSyncServiceError(
                "Paycor legal entity ID is invalid"
            )

        try:
            legal_entity_id = int(
                str(value).strip()
            )

        except (TypeError, ValueError) as exc:
            raise PaycorEmployeeSyncServiceError(
                "Paycor legal entity ID must be an integer"
            ) from exc

        if legal_entity_id <= 0:
            raise PaycorEmployeeSyncServiceError(
                "Paycor legal entity ID must be positive"
            )

        return legal_entity_id

    @staticmethod
    def _normalize_employee_number(
        value: Any,
    ) -> str | None:
        if value is None:
            return None

        normalized_value = str(value).strip()

        return normalized_value or None

    @classmethod
    def _require_employee_number(
        cls,
        value: Any,
    ) -> str:
        employee_number = (
            cls._normalize_employee_number(value)
        )

        if employee_number is None:
            raise PaycorEmployeeSyncServiceError(
                "Paycor employee number is required"
            )

        return employee_number

    @staticmethod
    def _get_maconomy_number(
        employee: dict[str, Any],
    ) -> str:
        value = employee.get("employeenumber")

        if (
            value is None
            or not str(value).strip()
        ):
            raise ValueError(
                "Maconomy did not return "
                "an employee number"
            )

        return str(value).strip()

    @staticmethod
    def _result(
        paycor_employee_id: uuid.UUID,
        paycor_employee_number: str,
        status: str,
        maconomy_employee_number: str | None,
        message: str,
    ) -> dict[str, Any]:
        return {
            "paycorEmployeeId": str(
                paycor_employee_id
            ),
            "paycorEmployeeNumber": (
                paycor_employee_number
            ),
            "status": status,
            "maconomyEmployeeNumber": (
                maconomy_employee_number
            ),
            "message": message,
        }

    @staticmethod
    def _failure_result(
        employee: dict[str, Any],
        message: str,
    ) -> dict[str, Any]:
        paycor_employee_id = employee.get(
            "paycorEmployeeId"
        )

        if paycor_employee_id is None:
            paycor_employee_id = employee.get(
                "id"
            )

        return {
            "paycorEmployeeId": (
                paycor_employee_id
            ),
            "paycorEmployeeNumber": (
                employee.get("employeeNumber")
            ),
            "status": "FAILED",
            "maconomyEmployeeNumber": None,
            "message": message,
        }

    @staticmethod
    def _is_missing_maconomy_entity_error(
        exc: Exception,
    ) -> bool:
        message = str(exc).lower()

        return (
            "http 422" in message
            and (
                "entityname" in message
                or "entity " in message
            )
            and (
                "does not exist" in message
                or "not found" in message
            )
        )
