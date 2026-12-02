"""Aggregate engagement values onto HubSpot Companies and their Contacts."""

from typing import Any

from app.features.hubspot_contact_consolidated_integration_v1.exceptions import (
    HubSpotError,
    MaconomyError,
)
from app.features.hubspot_contact_consolidated_integration_v1.mappers.job_text20_mapper import (
    MARKET_PROPERTY,
    JobText20Mapper,
)
from app.features.hubspot_contact_consolidated_integration_v1.services.job_hubspot_service import (
    JobHubSpotService,
)
from app.features.hubspot_contact_consolidated_integration_v1.services.maconomy_job_service import (
    MaconomyJobService,
)

CUSTOMER_CSE_FIELD = "theaccountmanagername"
CSE_PROPERTY = "cse"


def _error(stage: str, exc: MaconomyError | HubSpotError) -> dict[str, Any]:
    return {
        "stage": stage,
        "reason": exc.reason,
        "upstream_status": exc.upstream_status,
        "category": getattr(exc, "category", None),
        "correlation_id": getattr(exc, "correlation_id", None),
    }


def _update_context(updates: dict[str, Any], hubspot_id: str) -> dict[str, Any]:
    error = next(
        (
            item for item in updates["errors"]
            if item.get("source_id") == hubspot_id
            or hubspot_id in item.get("hubspot_ids", [])
        ),
        {},
    )
    return {
        "category": error.get("category"),
        "correlation_id": error.get("correlation_id"),
        "upstream_status": error.get("upstream_status"),
    }


class JobText20Service:
    """Company: text20 values and market. Contacts: their Customer's CSE and market."""

    def __init__(
        self, maconomy: MaconomyJobService, hubspot: JobHubSpotService
    ) -> None:
        self._maconomy = maconomy
        self._hubspot = hubspot

    async def run(self, customer_numbers: set[str]) -> dict[str, Any]:
        counts: dict[str, int] = {
            "customers_considered": 0,
            "jobs_read": 0,
            "companies_updated": 0,
            "companies_skipped": 0,
            "contacts_found": 0,
            "contacts_updated": 0,
        }
        errors: list[dict[str, Any]] = []
        try:
            await self._run(customer_numbers, counts, errors)
        except Exception:
            errors.append({
                "stage": "job_text20_enrichment",
                "reason": "unexpected_error",
            })
        return {
            "status": "partial_success" if errors else "success",
            # Kept for the monitoring screen's existing job summary line.
            "jobs_discovered": counts["jobs_read"],
            "groups_considered": counts["customers_considered"],
            "text20": counts,
            "errors": errors,
        }

    async def _run(
        self,
        customer_numbers: set[str],
        counts: dict[str, int],
        errors: list[dict[str, Any]],
    ) -> None:
        affected = {number for number in customer_numbers if number}
        counts["customers_considered"] = len(affected)
        if not affected:
            return

        try:
            jobs = await self._maconomy.all_jobs_for_customers(affected)
        except MaconomyError as exc:
            # An incomplete read must never clear HubSpot values.
            errors.append(_error(exc.stage, exc))
            return
        counts["jobs_read"] = len(jobs)

        values: dict[str, list[Any]] = {number: [] for number in affected}
        market_values: dict[str, list[Any]] = {number: [] for number in affected}
        for job in jobs:
            for field in ("text20", "specification4name"):
                if field not in job:
                    errors.append({
                        "stage": "job_text20_lookup",
                        "reason": f"missing_{field}_field",
                        "job_number": str(job.get("jobnumber") or "").strip(),
                    })
                    return
            number = str(job.get("customernumber") or "").strip()
            if number in values:
                values[number].append(job["text20"])
                market_values[number].append(job["specification4name"])

        properties = {
            number: JobText20Mapper.properties(values[number], market_values[number])
            for number in affected
        }

        try:
            company_ids = await self._hubspot.lookup_companies(affected)
        except HubSpotError as exc:
            errors.append(_error("hubspot_company_text20_lookup", exc))
            company_ids = None
        if company_ids is not None:
            counts["companies_skipped"] = len(affected - set(company_ids))
            await self._update_companies(company_ids, properties, counts, errors)

        await self._update_contacts(affected, properties, counts, errors)

    async def _update_companies(
        self,
        company_ids: dict[str, str],
        properties: dict[str, dict[str, str]],
        counts: dict[str, int],
        errors: list[dict[str, Any]],
    ) -> None:
        if not company_ids:
            return
        updates = await self._hubspot.update_properties_by_id(
            "company",
            {
                company_id: properties[number]
                for number, company_id in company_ids.items()
            },
        )
        counts["companies_updated"] = len(updates["confirmed_ids"])
        for number, company_id in company_ids.items():
            if company_id in updates["failed_ids"]:
                errors.append({
                    "stage": "hubspot_company_text20_update",
                    "reason": "update_unconfirmed",
                    "customer_number": number,
                    "hubspot_id": company_id,
                    **_update_context(updates, company_id),
                })

    async def _update_contacts(
        self,
        affected: set[str],
        properties: dict[str, dict[str, str]],
        counts: dict[str, int],
        errors: list[dict[str, Any]],
    ) -> None:
        """Give each Contact the same CSE and market as its Maconomy Customer."""
        try:
            cards = await self._maconomy.customer_cards(affected)
        except MaconomyError as exc:
            errors.append(_error(exc.stage, exc))
            return

        contact_properties: dict[str, dict[str, str]] = {}
        contact_owners: dict[str, str] = {}
        for number in sorted(affected):
            values = {MARKET_PROPERTY: properties[number][MARKET_PROPERTY]}
            # Same rule as CompanyMapper: a blank CSE is not sent.
            cse = str((cards.get(number) or {}).get(CUSTOMER_CSE_FIELD) or "").strip()
            if cse:
                values[CSE_PROPERTY] = cse
            try:
                contacts = await self._hubspot.contacts_for_customer(number)
            except HubSpotError as exc:
                errors.append({
                    **_error("hubspot_contact_search", exc),
                    "customer_number": number,
                })
                continue
            for contact in contacts:
                contact_properties[contact["hubspot_id"]] = values
                contact_owners[contact["hubspot_id"]] = number

        counts["contacts_found"] = len(contact_properties)
        if not contact_properties:
            return
        updates = await self._hubspot.update_properties_by_id(
            "contact", contact_properties
        )
        counts["contacts_updated"] = len(updates["confirmed_ids"])
        for contact_id in sorted(updates["failed_ids"]):
            errors.append({
                "stage": "hubspot_contact_job_update",
                "reason": "update_unconfirmed",
                "customer_number": contact_owners[contact_id],
                "hubspot_id": contact_id,
                **_update_context(updates, contact_id),
            })
