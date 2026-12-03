"""Constants for the Paycor-to-Maconomy User integration."""

from datetime import date


PAYCOR_MACONOMY_USER_ROUTER_PREFIX = "/paycor/maconomy-users"
PAYCOR_MACONOMY_USER_TAG = "paycor-maconomy-user-integration"

PAYCOR_USER_TYPE_FIELD_NAME = "User Type"
PAYCOR_LEGAL_ENTITY_CUSTOM_FIELDS_PATH = (
    "/v1/legalentities/{legal_entity_id}/customfields"
)
MAX_PAYCOR_CUSTOM_FIELD_PAGES = 1000

DEFAULT_EMPLOYEE_COMPANY_NUMBER = 100
DEFAULT_TO_VALID_USER = date(2046, 12, 31)
DEFAULT_ACCESS_CODE_EXPIRY_DATE = date(2050, 12, 31)

UNBLOCKED_ACCESS_CODE = 0
BLOCKED_ACCESS_CODE = 1

# Keys are normalized Paycor User Type values. Values are the exact
# corresponding Maconomy User Type values.
PAYCOR_TO_MACONOMY_USER_TYPE: dict[str, str] = {
    "biller": "Biller",
    "controller": "Controller",
    "finance ap": "Finance",
    "finance ar": "Finance",
    "finance ap/finance ar": "Finance",
    "hr manager": "HR",
    "client manager": "Manager",
    "engagement manager": "Manager",
    "client manager/engagement manager": "Manager",
    "admin": "System Admin",
    "system administrator": "System Administrator",
    "timekeeper": "Timekeeper",
}
