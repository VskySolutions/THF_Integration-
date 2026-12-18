"""Read-only monitoring summaries; historical step logs remain untouched."""

from collections import defaultdict
from types import SimpleNamespace
from typing import Any


def _detail(log: Any) -> dict[str, str]:
    return {
        "step": log.step or "employee",
        "action": log.action.value,
        "status": log.status.value,
        "message": log.message or "",
        "time": log.created_on_utc.strftime("%d %b %Y, %H:%M:%S UTC"),
    }


def employee_activity_summaries(
    paycor_logs: list[Any],
    sap_update_logs: list[Any],
    sap_base_url: str,
) -> tuple[list[Any], list[Any]]:
    """One display row per new attempt; keep uncorrelated legacy rows separate."""
    grouped: dict[tuple[str, Any], list[Any]] = defaultdict(list)
    for log in paycor_logs:
        destination = log.destination or (
            "SAP_CONCUR" if log.base_url.rstrip("/") == sap_base_url.rstrip("/")
            else "PAYCOR_MACONOMY"
        )
        # Legacy logs cannot safely be correlated by employee/time.
        key = log.attempt_id if log.attempt_id is not None else log.id
        grouped[(destination, key)].append(log)

    paycor_activity: list[Any] = []
    sap_activity: list[Any] = []
    for (destination, _), logs in grouped.items():
        logs.sort(key=lambda item: (item.created_on_utc, str(item.id)))
        latest = logs[-1]
        details = [_detail(log) for log in logs]
        if destination == "SAP_CONCUR":
            mapping = latest.employee_mapping_log
            sap_activity.append(SimpleNamespace(
                created_at=latest.created_on_utc,
                maconomy_employee_number=(
                    mapping.maconomy_employee_number if mapping else latest.paycor_employee_number
                ),
                sap_concur_user_id=mapping.sap_concur_user_id if mapping else None,
                action=latest.action.value,
                status=latest.status.value,
                old_version=None,
                new_version=None,
                message=latest.message,
                step_logs=details,
            ))
            continue

        main_log = next((log for log in reversed(logs) if (log.step or "employee") == "employee"), None)
        main_log = main_log or latest
        # An optional step failure must not turn an already-created Employee into a failure.
        failed_steps = [log for log in logs if log is not main_log and log.status.value == "FAILED"]
        message = main_log.message or ""
        if failed_steps:
            message += f"; {len(failed_steps)} related step(s) failed — see details"
        paycor_activity.append(SimpleNamespace(
            created_on_utc=latest.created_on_utc,
            paycor_employee_number=main_log.paycor_employee_number,
            paycor_employee_id=main_log.paycor_employee_id,
            instance=main_log.instance,
            action=main_log.action,
            status=main_log.status,
            message=message,
            employee_mapping_log=main_log.employee_mapping_log,
            paycor_employee_mapping_log_id=main_log.paycor_employee_mapping_log_id,
            base_url=main_log.base_url,
            step_logs=details,
        ))

    for log in sap_update_logs:
        sap_activity.append(SimpleNamespace(
            created_at=log.created_at,
            maconomy_employee_number=log.maconomy_employee_number,
            sap_concur_user_id=log.sap_concur_user_id,
            action=log.action,
            status=log.status,
            old_version=log.old_version,
            new_version=log.new_version,
            message=log.message,
            step_logs=[],
        ))

    paycor_activity.sort(key=lambda item: item.created_on_utc, reverse=True)
    sap_activity.sort(key=lambda item: item.created_at, reverse=True)
    return paycor_activity, sap_activity
