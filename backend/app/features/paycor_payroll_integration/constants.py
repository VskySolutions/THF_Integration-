"""Constants and static configurations for Paycor Payroll Integration."""

import enum

PAYCOR_PAYROLL_ROUTER_PREFIX = "/paycor/payroll"
PAYCOR_PAYROLL_TAG = "paycor-payroll-integration"


class IntegrationStatus(str, enum.Enum):
    """Execution status for payroll integration attempts."""
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"


class IntegrationAction(str, enum.Enum):
    """Operation action performed during payroll sync."""
    CREATE = "CREATE"
    UPDATE = "UPDATE"


# Default configuration constants
DEFAULT_COMPANY_NUMBER = "100"
DEFAULT_TRANSACTION_TYPE = "Payroll"
DEFAULT_TYPE_OF_ENTRY = "g"
DEFAULT_LEGAL_ENTITY_ID = 158797
DEFAULT_ENTITY_NAME = "-"  # Maconomy Entity dimension default value (shown as "Default" in Maconomy UI)

# Mapping of Paycor department keywords to Maconomy Entity dimension codes
DEPARTMENT_TO_ENTITY_MAPPING: dict[str, str] = {
    "assurance": "1",
    "tax": "2",
    "admin": "3",
    "gcs": "4",
    "cas": "5",
}
