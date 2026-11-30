"""Database operations for Paycor Payroll journal mappings."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.paycor_payroll_integration.models.payroll_journal_mapping_log import (
    PaycorPayrollJournalMappingLog,
)


async def get_mapping_by_planner_and_account(
    session: AsyncSession,
    *,
    legal_entity_id: int,
    planner_id: str,
    account_number: str,
    entity_code: str | None = None,
) -> PaycorPayrollJournalMappingLog | None:
    """Retrieve existing mapping log by legal entity, planner ID, account number, and entity code."""
    conditions = [
        PaycorPayrollJournalMappingLog.paycor_legal_entity_id == legal_entity_id,
        PaycorPayrollJournalMappingLog.paycor_planner_id == planner_id,
        PaycorPayrollJournalMappingLog.account_number == account_number,
    ]
    if entity_code is not None:
        conditions.append(PaycorPayrollJournalMappingLog.entity_code == entity_code)

    statement = select(PaycorPayrollJournalMappingLog).where(*conditions)
    return await session.scalar(statement)


async def create_pending_mapping(
    session: AsyncSession,
    *,
    legal_entity_id: int,
    planner_id: str,
    account_number: str,
    entity_code: str | None = None,
    lines_count: int | None = None,
    run_type: str | None = None,
) -> tuple[PaycorPayrollJournalMappingLog, bool]:
    """Create a pending mapping record for an account journal line, or fetch existing."""
    mapping = PaycorPayrollJournalMappingLog(
        paycor_legal_entity_id=legal_entity_id,
        paycor_planner_id=planner_id,
        account_number=account_number,
        entity_code=entity_code,
        lines_count=lines_count,
        paycor_run_type=run_type,
        maconomy_journal_number=None,
        maconomy_instance_id=None,
    )

    session.add(mapping)

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing_mapping = await get_mapping_by_planner_and_account(
            session,
            legal_entity_id=legal_entity_id,
            planner_id=planner_id,
            account_number=account_number,
            entity_code=entity_code,
        )
        if existing_mapping is None:
            raise
        return existing_mapping, False

    await session.refresh(mapping)
    return mapping, True


async def update_mapping(
    session: AsyncSession,
    mapping: PaycorPayrollJournalMappingLog,
    *,
    run_type: str | None = None,
    entity_code: str | None = None,
    lines_count: int | None = None,
    maconomy_journal_number: str | None = None,
    maconomy_instance_id: str | None = None,
) -> PaycorPayrollJournalMappingLog:
    """Update existing mapping log details."""
    if run_type is not None:
        mapping.paycor_run_type = run_type
    if entity_code is not None:
        mapping.entity_code = entity_code
    if lines_count is not None:
        mapping.lines_count = lines_count
    if maconomy_journal_number is not None:
        mapping.maconomy_journal_number = maconomy_journal_number
    if maconomy_instance_id is not None:
        mapping.maconomy_instance_id = maconomy_instance_id

    await session.commit()
    await session.refresh(mapping)
    return mapping


async def complete_mapping(
    session: AsyncSession,
    mapping: PaycorPayrollJournalMappingLog,
    *,
    maconomy_journal_number: str,
    maconomy_instance_id: str | None = None,
    entity_code: str | None = None,
    lines_count: int | None = None,
) -> PaycorPayrollJournalMappingLog:
    """Mark account mapping as completed with Maconomy journal identifiers."""
    return await update_mapping(
        session,
        mapping,
        maconomy_journal_number=maconomy_journal_number,
        maconomy_instance_id=maconomy_instance_id,
        entity_code=entity_code,
        lines_count=lines_count,
    )
