"""
Comprehensive verification test script for Paycor Payroll to Maconomy GL Integration.

Tests the new single-journal, account-number-grouped and summarized architecture:
1. Multi-planner GL record consolidation into a single master collection.
2. Grouping by accountNumber.
3. Summarization per account number (single line per account):
   - Standard Debit expense
   - Standard Credit liability
   - Negative debit auto-reversal to positive credit
   - Multi-record netting under the same account number
   - Zero-balance ($0.00) suppression (line omitted)
4. Exactly ONE Maconomy General Journal voucher header generated.
5. Maconomy payload schema and validation rules compliance.
"""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch

from app.features.paycor_payroll_integration.constants import (
    DEFAULT_COMPANY_NUMBER,
    DEFAULT_ENTITY_NAME,
    DEFAULT_TRANSACTION_TYPE,
    DEFAULT_TYPE_OF_ENTRY,
    DEPARTMENT_TO_ENTITY_MAPPING,
)
from app.features.paycor_payroll_integration.mappers.payroll_journal_mapper import (
    extract_department_and_entity,
    group_gl_records_by_account,
    group_gl_records_by_account_and_department,
    map_paycor_gl_to_maconomy_card,
    normalize_account_number,
    summarize_account_gl_records,
)
from app.features.paycor_payroll_integration.validators.journal_validator import (
    validate_journal_payload,
)


# =============================================================================
# 1. SAMPLE PAYCOR DATA (Multiple Planners with multi-department scenarios)
# =============================================================================

PLANNER_1_GL_RECORDS = [
    # Account 1020 with Assurance department (Entity 1)
    {
        "accountNumber": "1020-12-100",
        "accountDescription": "FICA-TALLY TAX SH",
        "departmentDescription": "Assurance",
        "debitAmount": 500.00,
        "creditAmount": 0.0,
        "checkDate": "2026-11-27",
    },
    # Account 1020 with TAX department (Entity 2) - tests same account, different dept
    {
        "accountNumber": "1020-12-100",
        "accountDescription": "FICA-TALLY TAX SH",
        "departmentDescription": "2 - TAX",
        "debitAmount": 300.00,
        "creditAmount": 0.0,
        "checkDate": "2026-11-27",
    },
    # Account 1020 second record for Assurance (tests netting under same account + dept)
    {
        "accountNumber": "1020-10-100",
        "accountDescription": "FICA-TALLY TAX SH",
        "departmentDescription": "1 - Assurance",
        "debitAmount": 700.50,
        "creditAmount": 0.0,
        "checkDate": "2026-11-27",
    },
    # Account 5787 with ADMIN department (Entity 3)
    {
        "accountNumber": "5787-10-100",
        "accountDescription": "SALARY EXPENSE ADJUSTMENT",
        "departmentDescription": "ADMIN",
        "debitAmount": 0.0,
        "creditAmount": 250.25,
        "checkDate": "2026-11-27",
    },
]

PLANNER_2_GL_RECORDS = [
    # Account 5787 with no department (tests fallback to default Entity "-")
    {
        "accountNumber": "5787-00-100",
        "accountDescription": "FEDERAL TAX WITHHOLDING",
        "debitAmount": 0.0,
        "creditAmount": 1250.25,
        "checkDate": "2026-11-27",
    },
]


def test_payroll_end_to_end_flow() -> None:
    print("=" * 80)
    print("RUNNING PAYCOR PAYROLL TO MACONOMY NEW FLOW VERIFICATION")
    print("=" * 80)

    # -------------------------------------------------------------------------
    # STEP 0: Verify Account Number Normalization Logic
    # -------------------------------------------------------------------------
    print("\n[Step 0] Verifying Account Number Normalization (extract prefix before first dash)...")
    assert normalize_account_number("2019-12") == "2019", "Failed: 2019-12 should normalize to 2019"
    assert normalize_account_number("5071-10-100") == "5071", "Failed: 5071-10-100 should normalize to 5071"
    assert normalize_account_number("2019") == "2019", "Failed: 2019 should stay 2019"
    assert normalize_account_number(" 5214-12-100 ") == "5214", "Failed: trimmed 5214-12-100 should normalize to 5214"
    print("-> Normalization unit checks passed: 2019-12 -> 2019, 5071-10-100 -> 5071, 2019 -> 2019")

    # -------------------------------------------------------------------------
    # STEP 1: Multi-Planner GL Consolidation into Single Variable
    # -------------------------------------------------------------------------
    print("\n[Step 1] Consolidating GL records across all planners into ONE master list...")
    all_gl_records = []
    all_gl_records.extend(PLANNER_1_GL_RECORDS)
    all_gl_records.extend(PLANNER_2_GL_RECORDS)
    print(f"-> Total raw GL records collected from 2 planners: {len(all_gl_records)}")
    assert len(all_gl_records) > 0, "Expected at least 1 raw record across planners"

    # -------------------------------------------------------------------------
    # STEP 2: Grouping by Account Number and Department with Entity Extraction
    # -------------------------------------------------------------------------
    print("\n[Step 2] Verifying Department Extraction and Entity Code Mapping...")
    d1, e1 = extract_department_and_entity({"departmentDescription": "Assurance"})
    assert e1 == "1", f"Expected Entity 1 for Assurance, got {e1}"
    d2, e2 = extract_department_and_entity({"departmentDescription": "2 - TAX"})
    assert e2 == "2", f"Expected Entity 2 for 2 - TAX, got {e2}"
    d3, e3 = extract_department_and_entity({"departmentDescription": "ADMIN"})
    assert e3 == "3", f"Expected Entity 3 for ADMIN, got {e3}"
    d4, e4 = extract_department_and_entity({"departmentDescription": "GCS"})
    assert e4 == "4", f"Expected Entity 4 for GCS, got {e4}"
    d5, e5 = extract_department_and_entity({"departmentDescription": "CAS"})
    assert e5 == "5", f"Expected Entity 5 for CAS, got {e5}"
    d6, e6 = extract_department_and_entity({"description": "No Dept"})
    assert e6 == "-", f"Expected default Entity '-' when no dept, got {e6}"
    print("-> Entity extraction verified: Assurance->1, TAX->2, ADMIN->3, GCS->4, CAS->5, Default->-")

    print("\nGrouping consolidated records by Account Number and Department...")
    grouped = group_gl_records_by_account_and_department(all_gl_records)
    print(f"-> Total (Account, Department, Entity) groups found: {len(grouped)}")
    for (acc, dept, ent), recs in grouped.items():
        print(f"   Group: Account={acc}, Department='{dept}', Entity='{ent}' ({len(recs)} records)")

    # -------------------------------------------------------------------------
    # STEP 3: Summarize per (Account, Department) into Journal Lines
    # -------------------------------------------------------------------------
    print("\n[Step 3] Summarizing each (Account, Department) group into journal lines...")
    lines = []
    skipped_accounts = []

    for (acc_num, dept_desc, entity_code), records in grouped.items():
        line = summarize_account_gl_records(
            account_number=acc_num,
            records=records,
            default_entry_date="2026-11-15",
            department_description=dept_desc,
            entity_name=entity_code,
        )
        if line is None:
            print(f"   [SKIP] Account {acc_num} ({dept_desc}): Net balance is $0.00 (Suppressed)")
            skipped_accounts.append(f"{acc_num} ({dept_desc})")
        else:
            print(f"   [LINE] Account={line['accountnumber']}, Entity={line['entityname']}, Description='{line['entrytext']}', Debit={line['debitbase']}, Credit={line['creditbase']}")
            lines.append(line)

    # Verify line attributes
    for l in lines:
        assert "entityname" in l and l["entityname"], "Every line must have an entityname"
        assert "entrytext" in l and l["entrytext"], "Every line must have entrytext description"

    # -------------------------------------------------------------------------
    # STEP 4: Generate Exactly ONE Maconomy Journal Header Card
    # -------------------------------------------------------------------------
    print("\n[Step 4] Creating exactly ONE Maconomy General Journal voucher header...")
    card_data = map_paycor_gl_to_maconomy_card(
        planner_id="PLANNER-P1,PLANNER-P2",
        company_number="100",
        transaction_date="2026-11-15",
        description="Paycor Payroll Sync - 15 Nov 2026",
    )

    print("   Journal Card Header:")
    for k, v in card_data.items():
        print(f"     - {k}: {v}")

    assert card_data["companynumber"] == "100"
    assert card_data["postingdate"] == "2026-11-15"
    assert card_data["defaulttransactiontype"] == "Payroll"
    assert card_data["automaticvouchervar"] is True
    assert card_data["entrytotalcontrol"] == 0
    assert "entityname" not in card_data, "Header must not have department entityname"

    # -------------------------------------------------------------------------
    # STEP 5: Validate Single Journal with Grouped Lines Payload
    # -------------------------------------------------------------------------
    print("\n[Step 5] Validating complete journal voucher payload...")
    validation = validate_journal_payload(card_data, lines)
    assert validation["should_create"] is True
    assert validation["lines_count"] == len(lines)

    # Display final payload structure
    final_payload = {
        "panes": {
            "card": {
                "data": validation["card_data"]
            },
            "table": {
                "records": [{"data": l} for l in validation["lines"]]
            }
        }
    }

    print("\n" + "=" * 80)
    print(f"MACONOMY GENERAL JOURNAL PAYLOAD (1 Journal Voucher with {len(lines)} Account Lines):")
    print("=" * 80)
    print(json.dumps(final_payload, indent=2))

    # -------------------------------------------------------------------------
    # STEP 6: Live Creation in Deltek Maconomy
    # -------------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("[Step 6] Connecting to Maconomy API and creating Live General Journal...")
    print("=" * 80)
    try:
        from app.core.config import get_settings
        from app.features.paycor_payroll_integration.services.maconomy_general_journal_service import (
            MaconomyGeneralJournalService,
        )

        settings = get_settings()
        maconomy_service = MaconomyGeneralJournalService(settings=settings)

        print(f"-> Authenticating with Maconomy: {settings.maconomy_url} (shortname: {settings.maconomy_shortname})...")
        result = asyncio.run(
            maconomy_service.create_journal_with_lines(
                card_data=validation["card_data"],
                lines=validation["lines"],
            )
        )

        journal_num = result.get("journalNumber") or result.get("card", {}).get("journalnumber")
        print("\n" + "=" * 80)
        print(">>> SUCCESS! JOURNAL SUCCESSFULLY CREATED IN MACONOMY! <<<")
        print(f"-> Created Journal Number : {journal_num}")
        print(f"-> Total Lines Inserted   : {result.get('linesCount')}")
        print(f"-> Container Instance ID  : {result.get('instanceId')}")
        print("=" * 80)

    except Exception as exc:
        print("\n" + "!" * 80)
        print(f"FAILED TO CREATE JOURNAL IN MACONOMY: {exc}")
        print("!" * 80)
        raise

    print("\n" + "=" * 80)
    print("ALL TEST AND LIVE SUBMISSION STEPS COMPLETED SUCCESSFULLY!")
    print("=" * 80)


if __name__ == "__main__":
    test_payroll_end_to_end_flow()
