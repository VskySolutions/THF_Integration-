"""Persist one monitoring summary per Employee sync invocation."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.paycor_integration.models.employee_sync_execution import (
    EmployeeSyncExecution,
)
from app.features.paycor_integration.models.integration_log import PaycorIntegrationLog
from app.features.paycor_integration.services.integration_log_service import execution_context


def _outcomes(source: str, action: str, result: Any) -> tuple[int, int, int, int, list[dict]]:
    if source == "SAP_CONCUR" and isinstance(result, dict) and "total_fetched" in result:
        results = result.get("results", [])
        return (
            result.get("total_fetched", 0), result.get("updated", 0),
            result.get("failed", 0), result.get("skipped", 0),
            [row for row in results if row.get("action") != "SKIPPED"],
        )
    if action == "UPDATE" and isinstance(result, dict) and "totalChecked" in result:
        return (
            result["totalChecked"], result["updatedCount"],
            result["failedCount"], result["skippedCount"], result["results"],
        )
    rows = result if isinstance(result, list) else [result]
    return (
        len(rows), sum(row.get("status") in {"CREATED", "UPDATED"} for row in rows),
        sum(row.get("status") == "FAILED" for row in rows),
        sum(row.get("status") == "SKIPPED" for row in rows), rows,
    )


def _finish(run: EmployeeSyncExecution, result: Any, entities: set[str]) -> None:
    checked, succeeded, failed, skipped, rows = _outcomes(run.source, run.action, result)
    run.total_checked = checked
    run.succeeded = succeeded
    run.failed = failed
    run.skipped = skipped
    run.employee_results = jsonable_encoder(rows)
    run.legal_entities = sorted(entities)
    run.finished_at = datetime.now(timezone.utc)
    run.status = (
        "PARTIAL" if failed and succeeded else "FAILED" if failed else "SUCCESS"
    )
    if checked == 0:
        run.message = "No eligible employees found" if run.action == "CREATE" else "No employees checked"
    elif run.action == "UPDATE" and not succeeded and not failed:
        run.message = f"{checked} checked; {skipped} already up to date; 0 updated; 0 failed"
    elif run.action == "CREATE" and not succeeded and not failed:
        run.message = f"{checked} checked; 0 created; {skipped} already exist; 0 failed"
    else:
        verb = "created" if run.action == "CREATE" else "updated"
        run.message = f"{checked} checked; {succeeded} {verb}; {failed} failed; {skipped} skipped"


async def run_employee_execution(
    session: AsyncSession,
    *,
    source: str,
    action: str,
    operation: Callable[[], Awaitable[Any]],
) -> Any:
    run_id = uuid.uuid4()
    run = EmployeeSyncExecution(
        id=run_id, source=source, action=action, status="RUNNING",
        started_at=datetime.now(timezone.utc), legal_entities=[], employee_results=[],
    )
    session.add(run)
    await session.commit()
    with execution_context(run_id) as entities:
        try:
            result = await operation()
            # Employee-level rollbacks expire all objects in the shared session,
            # even when expire_on_commit=False. Reload explicitly in async IO.
            run = await session.get(
                EmployeeSyncExecution, run_id, populate_existing=True
            )
            _finish(run, result, entities)
            if source == "PAYCOR_MACONOMY":
                related_logs = (await session.scalars(
                    select(PaycorIntegrationLog).where(
                        PaycorIntegrationLog.run_id == run_id,
                    )
                )).all()
                failed_steps = [
                    log for log in related_logs
                    if log.destination == "PAYCOR_MACONOMY"
                    and log.step != "employee"
                    and log.status.value == "FAILED"
                ]
                if failed_steps:
                    run.message += f"; {len(failed_steps)} related Maconomy step(s) failed — see details"
                    if run.status == "SUCCESS":
                        run.status = "PARTIAL"
                sap_logs = [log for log in related_logs if log.destination == "SAP_CONCUR"]
                if action == "CREATE" and sap_logs:
                    sap_run = EmployeeSyncExecution(
                        id=uuid.uuid4(), source="SAP_CONCUR", action="CREATE",
                        status="RUNNING", started_at=run.started_at,
                        legal_entities=sorted(entities), employee_results=[],
                    )
                    _finish(sap_run, [
                        {
                            "employee_number": log.paycor_employee_number,
                            "status": "FAILED" if log.status.value == "FAILED" else "CREATED",
                            "message": log.message,
                            "paycorEmployeeId": str(log.paycor_employee_id),
                            "attempt_id": str(log.attempt_id) if log.attempt_id else None,
                            "parentRunId": str(run_id),
                        }
                        for log in sap_logs
                    ], entities)
                    sap_run.started_at = run.started_at
                    session.add(sap_run)
            await session.commit()
            return result
        except Exception as exc:
            await session.rollback()
            run = await session.get(
                EmployeeSyncExecution, run_id, populate_existing=True
            )
            run.status = "FAILED"
            run.message = f"Employee {action.lower()} execution failed: {exc}"
            run.finished_at = datetime.now(timezone.utc)
            run.legal_entities = sorted(entities)
            await session.commit()
            raise
