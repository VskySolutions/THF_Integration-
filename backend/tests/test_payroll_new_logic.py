"""Functional & validation test suite for the updated Paycor -> Maconomy payroll logic."""

from app.features.paycor_payroll_integration.mappers.payroll_journal_mapper import (
    group_transformed_gl_records,
    summarize_account_gl_records,
    transform_gl_record,
)


def test_exclusions() -> None:
    for bad_acc in ["99999", "O", "UNASSIGNED", ""]:
        res, reason = transform_gl_record({"accountNumber": bad_acc, "departmentCode": "500112"})
        assert res is None and reason is not None, f"Expected exclusion for account {bad_acc!r}"

    for bad_dept in ["99999", "O", "UNASSIGNED"]:
        res, reason = transform_gl_record({"accountNumber": "1019", "departmentCode": bad_dept})
        assert res is None and reason is not None, f"Expected exclusion for dept {bad_dept!r}"


def test_no_dash_formats() -> None:
    # 4-digit no-dash reads last 2 digits of departmentCode
    rec1, _ = transform_gl_record({"accountNumber": "1019", "departmentCode": "500121"})
    assert rec1 is not None
    assert rec1["account_number"] == "1019"
    assert rec1["worklocation"] == "2"
    assert rec1["dept"] == "1"
    assert rec1["actual_dept_number"] == "500121"
    assert rec1["stkh"] is None

    # 6-digit no-dash takes first 4 digits for account_number, last 2 of departmentCode for wl/dept
    rec2, _ = transform_gl_record({"accountNumber": "514052", "departmentCode": "514052"})
    assert rec2 is not None
    assert rec2["account_number"] == "5140"
    assert rec2["worklocation"] == "5"
    assert rec2["dept"] == "2"

    # Missing departmentCode falls back to '-'
    rec3, _ = transform_gl_record({"accountNumber": "1019", "departmentCode": ""})
    assert rec3 is not None
    assert rec3["worklocation"] == "-"
    assert rec3["dept"] == "-"


def test_dashed_formats() -> None:
    # 1-dash
    rec1, _ = transform_gl_record({"accountNumber": "1020-12", "departmentCode": "500112"})
    assert rec1 is not None
    assert (rec1["account_number"], rec1["worklocation"], rec1["dept"], rec1["stkh"]) == ("1020", "1", "2", None)

    # Invalid 1-dash
    bad1, _ = transform_gl_record({"accountNumber": "1020-AB", "departmentCode": "500112"})
    assert bad1 is None

    # 2-dash (stakeholder)
    rec2, _ = transform_gl_record({"accountNumber": "5019-12-100", "departmentCode": "511012"})
    assert rec2 is not None
    assert (rec2["account_number"], rec2["worklocation"], rec2["dept"], rec2["stkh"]) == ("5019", "1", "2", "100")

    # 3-dash (excluded)
    rec3, reason3 = transform_gl_record({"accountNumber": "2019-12-45-100", "departmentCode": "511012"})
    assert rec3 is None and reason3 is not None


def test_grouping_and_summarization() -> None:
    raw = [
        {"accountNumber": "5110-12", "departmentCode": "511012", "debitAmount": 100.0, "creditAmount": 0.0, "checkDate": "2026-11-15"},
        {"accountNumber": "5110-12-100", "departmentCode": "511012", "debitAmount": 0.0, "creditAmount": 25.50, "checkDate": "2026-11-15"},
        {"accountNumber": "5110-12", "departmentCode": "511012", "debitAmount": 50.0, "creditAmount": 0.0, "checkDate": "2026-11-15"},
        # Net zero group -> should be suppressed
        {"accountNumber": "5214-21", "departmentCode": "521421", "debitAmount": 10.0, "creditAmount": 10.0, "checkDate": "2026-11-15"},
    ]
    transformed = [t for r in raw if (t := transform_gl_record(r)[0]) is not None]
    grouped = group_transformed_gl_records(transformed)

    assert len(grouped) == 3, f"Expected 3 groups (standard, stkh=100, zero), got {len(grouped)}"

    std_line = summarize_account_gl_records(
        account_number="5110",
        records=grouped[("2", "5110", "1", None)],
        entity_name="2",
        work_location="1",
        stkh=None,
    )
    assert std_line is not None
    assert std_line["debitbase"] == 15000.0  # 150.00 * 100
    assert std_line["creditbase"] == 0.0
    assert std_line["specification4name"] == "TLH"
    assert std_line["entrytext"] == "511012"

    stkh_line = summarize_account_gl_records(
        account_number="5110",
        records=grouped[("2", "5110", "1", "100")],
        entity_name="2",
        work_location="1",
        stkh="100",
    )
    assert stkh_line is not None
    assert stkh_line["debitbase"] == 0.0
    assert stkh_line["creditbase"] == 2550.0  # 25.50 * 100
    assert stkh_line["entrytext"] == "511012(100)"

    zero_line = summarize_account_gl_records(
        account_number="5214",
        records=grouped[("1", "5214", "2", None)],
        entity_name="1",
        work_location="2",
        stkh=None,
    )
    assert zero_line is None


if __name__ == "__main__":
    test_exclusions()
    test_no_dash_formats()
    test_dashed_formats()
    test_grouping_and_summarization()
    print("ALL PAYROLL FUNCTIONAL & VALIDATION TESTS PASSED!")
