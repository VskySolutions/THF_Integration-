from datetime import UTC, datetime, time
from typing import Literal
from uuid import UUID

from sqlalchemy import BigInteger, and_, func, literal, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.features.sap_concur_engagements_and_tasks_integration.models import (
    SAPConcurEngagementTaskIntegrationLog as Log,
    SAPConcurEngagementTaskMapping as Mapping,
)
from app.features.sap_concur_engagements_and_tasks_integration.models.integration_log import (
    EngagementTaskIntegrationAction,
    EngagementTaskIntegrationStatus,
)
from app.features.sap_concur_engagements_and_tasks_integration.schemas.engagement_task_records import (
    EngagementRecord,
    EngagementTaskDetailQuery,
    EngagementTaskExecutionPage,
    EngagementTaskExecutionRecord,
    EngagementTaskExecutionSummary,
    EngagementTaskListQuery,
    EngagementTaskLogRecord,
    EngagementTaskMappingRecord,
    EngagementTaskPageMeta,
    TaskLogRecord,
)
from app.features.sap_concur_engagements_and_tasks_integration.services.integration_log_service import (
    RUN_LEVEL_CODE,
    engagement_task_result,
    engagement_task_status,
    run_level_result,
)

_RUN_LEVEL = and_(
    Log.maconomy_jobnumber == RUN_LEVEL_CODE, Log.maconomy_tasknumber == RUN_LEVEL_CODE
)
_NEWEST_LOG_FIRST = (Log.created_on_utc.desc(), Log.id.desc())
_HAS_SUCCESS = (
    func.count().filter(Log.status == EngagementTaskIntegrationStatus.SUCCESS) > 0
).label("has_success")
_HAS_FAILURE = (
    func.count().filter(Log.status == EngagementTaskIntegrationStatus.FAILED) > 0
).label("has_failure")


def _engagements():
    return (
        select(
            Log.request_id,
            Log.maconomy_jobnumber,
            func.max(Log.created_on_utc).label("latest_log_at"),
            _HAS_SUCCESS,
            _HAS_FAILURE,
        )
        .where(~_RUN_LEVEL)
        .group_by(Log.request_id, Log.maconomy_jobnumber)
    )


def _page_offset(query: EngagementTaskDetailQuery):
    return literal((query.page_no - 1) * query.page_count, type_=BigInteger())


def _trigger(
    action: EngagementTaskIntegrationAction,
) -> Literal["scheduled_sync", "manual_retry"]:
    return (
        "manual_retry"
        if action == EngagementTaskIntegrationAction.RETRY_CREATE
        else "scheduled_sync"
    )


async def list_engagement_task_executions(
    session: AsyncSession, query: EngagementTaskListQuery
) -> EngagementTaskExecutionPage:
    latest = func.max(Log.created_on_utc)
    matching = (
        select(
            Log.request_id.label("execution_id"),
            latest.label("created_on_utc"),
            _HAS_SUCCESS,
            _HAS_FAILURE,
        )
        .where(Log.request_id.is_not(None))
        .group_by(Log.request_id)
    )
    if query.created_on_utc is not None:
        matching = matching.having(
            latest.between(
                datetime.combine(query.created_on_utc, time.min, tzinfo=UTC),
                datetime.combine(query.created_on_utc, time.max, tzinfo=UTC),
            )
        )

    matched = matching.cte("matching_executions")
    page = (
        select(matched)
        .order_by(matched.c.created_on_utc.desc(), matched.c.execution_id.desc())
        .limit(query.page_count)
        .offset(_page_offset(query))
        .cte("execution_page")
    )
    jobs = (
        _engagements().where(Log.request_id.in_(select(page.c.execution_id))).subquery()
    )
    counts = (
        select(
            jobs.c.request_id,
            func.count().label("total_engagements_processed"),
            func.count()
            .filter(jobs.c.has_success, ~jobs.c.has_failure)
            .label("total_successful"),
            func.count()
            .filter(~jobs.c.has_success, jobs.c.has_failure)
            .label("total_failed"),
            func.count()
            .filter(~jobs.c.has_success, ~jobs.c.has_failure)
            .label("total_skipped"),
            func.count()
            .filter(jobs.c.has_success, jobs.c.has_failure)
            .label("total_partially_successful"),
        )
        .group_by(jobs.c.request_id)
        .subquery()
    )
    latest_action = (
        select(Log.action)
        .where(Log.request_id == page.c.execution_id)
        .order_by(*_NEWEST_LOG_FIRST)
        .limit(1)
        .scalar_subquery()
    )
    total = select(func.count().label("out_of_records")).select_from(matched).subquery()
    # Anchor on the total so even an empty page carries its matching count.
    rows = (
        await session.execute(
            select(
                page,
                latest_action.label("latest_action"),
                total.c.out_of_records,
                counts,
            )
            .select_from(
                total.outerjoin(page, true()).outerjoin(
                    counts, counts.c.request_id == page.c.execution_id
                )
            )
            .order_by(page.c.created_on_utc.desc(), page.c.execution_id.desc())
        )
    ).all()
    records = [
        EngagementTaskExecutionSummary(
            execution_id=row.execution_id,
            created_on_utc=row.created_on_utc.astimezone(UTC),
            trigger=_trigger(row.latest_action),
            status=engagement_task_status(
                succeeded=row.has_success, failed=row.has_failure
            ),
            total_engagements_processed=row.total_engagements_processed or 0,
            total_successful=row.total_successful or 0,
            total_failed=row.total_failed or 0,
            total_skipped=row.total_skipped or 0,
            total_partially_successful=row.total_partially_successful or 0,
        )
        for row in rows
        if row.execution_id is not None
    ]
    return EngagementTaskExecutionPage(
        meta=EngagementTaskPageMeta(
            page_no=query.page_no,
            page_count=query.page_count,
            total_rows=len(records),
            out_of_records=rows[0].out_of_records,
        ),
        records=records,
    )


async def get_engagement_task_execution(
    session: AsyncSession, execution_id: UUID, query: EngagementTaskDetailQuery
) -> EngagementTaskExecutionRecord | None:
    latest_log = (
        select(Log)
        .where(Log.request_id == execution_id)
        .order_by(*_NEWEST_LOG_FIRST)
        .limit(1)
    )
    execution = (
        select(
            func.max(Log.created_on_utc).label("created_on_utc"),
            _HAS_SUCCESS,
            _HAS_FAILURE,
            latest_log.with_only_columns(Log.action)
            .scalar_subquery()
            .label("latest_action"),
            latest_log.with_only_columns(Log.status)
            .where(_RUN_LEVEL)
            .scalar_subquery()
            .label("run_level_status"),
        )
        .where(Log.request_id == execution_id)
        .group_by(Log.request_id)
        .subquery()
    )
    jobs = (
        _engagements()
        .where(Log.request_id == execution_id)
        .cte("execution_engagements")
    )
    page = (
        select(jobs)
        .order_by(jobs.c.latest_log_at.desc(), jobs.c.maconomy_jobnumber)
        .limit(query.page_count)
        .offset(_page_offset(query))
        .subquery()
    )
    total = select(func.count()).select_from(jobs).scalar_subquery()
    # Keep the execution on empty pages and join item logs only for the page's jobs.
    rows = (
        await session.execute(
            select(
                execution,
                total.label("out_of_records"),
                page.c.has_success.label("job_has_success"),
                page.c.has_failure.label("job_has_failure"),
                Log,
                Mapping,
            )
            .select_from(execution)
            .outerjoin(page, true())
            .outerjoin(
                Log,
                and_(
                    Log.request_id == page.c.request_id,
                    Log.maconomy_jobnumber == page.c.maconomy_jobnumber,
                    ~_RUN_LEVEL,
                ),
            )
            .outerjoin(Mapping, Mapping.id == Log.sap_concur_engagement_task_mapping_id)
            .options(
                load_only(
                    Log.id,
                    Log.maconomy_jobnumber,
                    Log.maconomy_tasknumber,
                    Log.action,
                    Log.status,
                    Log.created_on_utc,
                    Log.message,
                ),
                load_only(
                    Mapping.id,
                    Mapping.sap_concur_engagement_id,
                    Mapping.sap_concur_task_id,
                ),
            )
            .order_by(
                page.c.latest_log_at.desc(),
                page.c.maconomy_jobnumber,
                *_NEWEST_LOG_FIRST,
            )
        )
    ).all()
    if not rows:
        return None

    records: dict[str, EngagementRecord] = {}
    for row in rows:
        log = row._mapping[Log]
        if log is None:
            continue
        job = records.get(log.maconomy_jobnumber)
        if job is None:
            job = EngagementRecord(
                maconomy_jobnumber=log.maconomy_jobnumber,
                status=engagement_task_status(
                    succeeded=row.job_has_success, failed=row.job_has_failure
                ),
                result="",
                parent_outcome=None,
                tasks=[],
            )
            records[log.maconomy_jobnumber] = job
        if not log.maconomy_tasknumber and job.parent_outcome is not None:
            continue

        mapping = row._mapping[Mapping]
        outcome = EngagementTaskLogRecord(
            log_id=log.id,
            action=log.action,
            status=log.status,
            created_on_utc=log.created_on_utc.astimezone(UTC),
            result=engagement_task_result(log),
            mapping=EngagementTaskMappingRecord(
                mapping_id=mapping.id,
                sap_concur_engagement_id=mapping.sap_concur_engagement_id,
                sap_concur_task_id=mapping.sap_concur_task_id,
            )
            if mapping is not None
            else None,
        )
        if log.maconomy_tasknumber:
            job.tasks.append(
                TaskLogRecord(
                    maconomy_tasknumber=log.maconomy_tasknumber, **outcome.model_dump()
                )
            )
        else:
            job.parent_outcome = outcome

    for job in records.values():
        count = len(job.tasks)
        label = "task" if count == 1 else "tasks"
        summary = f"{count} {label} processed."
        job.result = (
            f"{job.parent_outcome.result} {summary}" if job.parent_outcome else summary
        )

    header = rows[0]
    label = "engagement" if header.out_of_records == 1 else "engagements"
    result = (
        run_level_result(header.run_level_status)
        if header.run_level_status is not None
        else f"{header.out_of_records} {label} processed."
    )
    return EngagementTaskExecutionRecord(
        execution_id=execution_id,
        created_on_utc=header.created_on_utc.astimezone(UTC),
        trigger=_trigger(header.latest_action),
        status=engagement_task_status(
            succeeded=header.has_success, failed=header.has_failure
        ),
        result=result,
        meta=EngagementTaskPageMeta(
            page_no=query.page_no,
            page_count=query.page_count,
            total_rows=len(records),
            out_of_records=header.out_of_records,
        ),
        records=list(records.values()),
    )
