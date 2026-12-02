"""Read Maconomy jobs and Customer cards for the job enrichment phase."""

from typing import Any

from app.features.hubspot_contact_consolidated_integration_v1.constants import (
    JOB_TEXT20_FIELDS,
)
from app.features.hubspot_contact_consolidated_integration_v1.exceptions import (
    MaconomyError,
)
from app.features.hubspot_contact_consolidated_integration_v1.services.maconomy_service import (
    MaconomyService,
)

JOB_PAGE_SIZE = 500
MAX_JOB_RECORDS = 100000


class MaconomyJobService:
    def __init__(self, maconomy: MaconomyService) -> None:
        self._maconomy = maconomy

    async def customer_cards(
        self, customer_numbers: set[str]
    ) -> dict[str, dict[str, Any]]:
        """Read Customer cards (for CSE) without the discovery date window."""
        return await self._maconomy.get_customers_by_numbers(customer_numbers)

    async def all_jobs_for_customers(
        self, customer_numbers: set[str]
    ) -> list[dict[str, Any]]:
        """Read open, non-template engagements, regardless of date."""
        return await self._read_for_customers(
            customer_numbers,
            "(Template = false) and (not closed)",
            "job_text20_lookup",
            JOB_TEXT20_FIELDS,
        )

    async def _read_for_customers(
        self,
        customer_numbers: set[str],
        base_restriction: str,
        stage: str,
        fields: list[str] = JOB_TEXT20_FIELDS,
    ) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        numbers = sorted(number for number in customer_numbers if number)
        for offset in range(0, len(numbers), 25):
            chunk = numbers[offset : offset + 25]
            restriction = " or ".join(
                f"customernumber='{number.replace(chr(39), chr(39) * 2)}'"
                for number in chunk
            )
            jobs.extend(await self._read_all(
                f"{base_restriction} and ({restriction})",
                stage,
                fields,
            ))
        return jobs

    async def _read_all(
        self,
        restriction: str,
        stage: str,
        fields: list[str] = JOB_TEXT20_FIELDS,
    ) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        offset = 0
        prior_page: tuple[str, str] | None = None
        while True:
            page = await self._maconomy._filter_records(
                container="jobs",
                restriction=restriction,
                fields=fields,
                limit=JOB_PAGE_SIZE,
                offset=offset,
                stage=stage,
            )
            if not page:
                break
            fingerprint = (
                str(page[0].get("jobnumber") or ""),
                str(page[-1].get("jobnumber") or ""),
            )
            if offset and fingerprint == prior_page:
                raise MaconomyError(
                    "Maconomy jobs filter repeated a page",
                    stage=stage,
                    reason="pagination_failed",
                )
            jobs.extend(page)
            if len(jobs) > MAX_JOB_RECORDS:
                raise MaconomyError(
                    "Maconomy jobs filter exceeded the supported page limit",
                    stage=stage,
                    reason="job_limit_reached",
                )
            if len(page) < JOB_PAGE_SIZE:
                break
            prior_page = fingerprint
            offset += len(page)
        return jobs
