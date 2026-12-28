"""Standalone script to create a Maconomy General Journal and submit one test line."""

import asyncio
import json

from app.core.config import get_settings
from app.features.paycor_payroll_integration.mappers.payroll_journal_mapper import (
    map_paycor_gl_to_maconomy_card,
)
from app.features.paycor_payroll_integration.services.maconomy_general_journal_service import (
    MaconomyGeneralJournalService,
)


async def main() -> None:
    settings = get_settings()
    maconomy_service = MaconomyGeneralJournalService(settings=settings)

    card_data = map_paycor_gl_to_maconomy_card(
        planner_id="MANUAL_TEST",
        transaction_date="2026-11-01",
        description="Manual Single-Line Test (5140 / 21791.69)",
    )

    test_line = {
        "accountnumber": "51407",
        "debitbase": 0.0,
        "creditbase": 00,
        "entrydate": "2026-11-01",
        "entrytext": "5140212",
        "typeofentry": "g",
        "entityname": "1",
        "specification4name": "*",
    }

    print("Submitting card_data:")
    print(json.dumps(card_data, indent=2))
    print("\nSubmitting test_line:")
    print(json.dumps(test_line, indent=2))

    result = await maconomy_service.create_journal_with_lines(
        card_data=card_data,
        lines=[test_line],
    )

    print("\nMaconomy result:")
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
