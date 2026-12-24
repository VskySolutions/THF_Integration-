from enum import Enum


class IntegrationStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    PARTIALLY_SUCCESS = "PARTIALLY_SUCCESS"


class IntegrationAction(str, Enum):
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    RETRY_CREATE = "RETRY_CREATE"
    # Legacy PG enum label still present on historical log rows
    RETRY = "RETRY"


class ProcessingStage(str, Enum):
    REPORT_FETCH = "REPORT_FETCH"
    EXPENSE_SHEET_CREATION = "EXPENSE_SHEET_CREATION"
    EXPENSE_LINE_CREATION = "EXPENSE_LINE_CREATION"
    SUBMISSION = "SUBMISSION"
    APPROVAL = "APPROVAL"
    COMPLETED = "COMPLETED"


NO_EXPENSE_REPORT_ID = "N/A"
MISSING_EXPENSE_REPORT_ID_MESSAGE = (
    "SAP Concur report in sync window is missing a report ID"
)
EXPENSE_RETRY_ACTIONS = (IntegrationAction.RETRY_CREATE, IntegrationAction.RETRY)
