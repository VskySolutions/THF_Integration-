"""Aggregate engagement text20 values onto HubSpot Companies."""

from typing import Any

from app.features.hubspot_contact_consolidated_integration_v1.exceptions import (
    HubSpotError,
    MaconomyError,
)
from app.features.hubspot_contact_consolidated_integration_v1.mappers.job_text20_mapper import (
    JobText20Mapper,
)
from app.features.hubspot_contact_consolidated_integration_v1.services.job_hubspot_service import (
    JobHubSpotService,
)
from app.features.hubspot_contact_consolidated_integration_v1.services.maconomy_job_service import (
    MaconomyJobService,
)


def _error(stage: str, exc: MaconomyError | HubSpotError) -> dict[str, Any]:
    return {
        "stage": stage,
        "reason": exc.reason,
        "upstream_status": exc.upstream_status,
        "category": getattr(exc, "category", None),
        "correlation_id": getattr(exc, "correlation_id", None),
    }


class JobText20Service:
    def __init__(
        self, maconomy: MaconomyJobService, hubspot: JobHubSpotService
    ) -> None:
        self._maconomy = maconomy
        self._hubspot = hubspot

    async def run(self, customer_numbers: set[str]) -> dict[str, Any]:
        result: dict[str, Any] = {
            "customers_considered": 0,
            "companies_updated": 0,
            "companies_skipped": 0,
            "errors": [],
        }
        try:
            await self._run(customer_numbers, result)
        except Exception:
            result["errors"].append({
                "stage": "job_text20_enrichment",
                "reason": "unexpected_error",
            })
        return result

    async def _run(
        self,
        customer_numbers: set[str],
        result: dict[str, Any],
    ) -> None:
        affected = {number for number in customer_numbers if number}
        result["customers_considered"] = len(affected)
        if not affected:
            return

        try:
            jobs = await self._maconomy.all_jobs_for_customers(affected)
        except MaconomyError as exc:
            # An incomplete read must never clear HubSpot values.
            result["errors"].append(_error(exc.stage, exc))
            return

        values: dict[str, list[Any]] = {number: [] for number in affected}
        for job in jobs:
            if "text20" not in job:
                result["errors"].append({
                    "stage": "job_text20_lookup",
                    "reason": "missing_text20_field",
                    "job_number": str(job.get("jobnumber") or "").strip(),
                })
                return
            number = str(job.get("customernumber") or "").strip()
            if number in values:
                values[number].append(job["text20"])

        try:
            company_ids = await self._hubspot.lookup_companies(affected)
        except HubSpotError as exc:
            result["errors"].append(_error("hubspot_company_text20_lookup", exc))
            return

        result["companies_skipped"] = len(affected - set(company_ids))
        if not company_ids:
            return
        updates = await self._hubspot.update_properties_by_id(
            "company",
            {
                company_id: JobText20Mapper.properties(values[number])
                for number, company_id in company_ids.items()
            },
        )
        result["companies_updated"] = len(updates["confirmed_ids"])
        for number, company_id in company_ids.items():
            if company_id not in updates["failed_ids"]:
                continue
            context = next(
                (
                    error for error in updates["errors"]
                    if error.get("source_id") == company_id
                    or company_id in error.get("hubspot_ids", [])
                ),
                {},
            )
            result["errors"].append({
                "stage": "hubspot_company_text20_update",
                "reason": "update_unconfirmed",
                "customer_number": number,
                "hubspot_id": company_id,
                "category": context.get("category"),
                "correlation_id": context.get("correlation_id"),
                "upstream_status": context.get("upstream_status"),
            })
