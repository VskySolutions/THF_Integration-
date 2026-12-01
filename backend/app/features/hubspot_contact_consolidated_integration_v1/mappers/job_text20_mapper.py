"""Map engagement text20 values to HubSpot Company properties."""

from collections.abc import Iterable
from typing import Any

SOCIAL_INVITE_PROPERTY = "client_social_invite"
FINREP_INVITE_PROPERTY = "invite_to_finrep"
THF_SERVICE_EDUCATION_PROPERTY = "thf_service_education"
THF_OFFICE_PROPERTY = "thf_office"

SOCIAL_INVITE_VALUE = "Tax Event"
FINREP_INVITE_VALUE = "FINREP Conference"
THF_SERVICE_EDUCATION_VALUES = ("Tax", "Audit-Insurance", "Audit-NFP", "CAS", "GCS")
THF_OFFICE_VALUES = ("Lakeland", "Dade City", "Panama City-Bay County", "Tallahassee", "TAMPA")


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


class JobText20Mapper:
    @staticmethod
    def properties(text20_values: Iterable[Any]) -> dict[str, str]:
        """Return all three properties; empty values clear HubSpot."""
        found = {
            _normalize(part)
            for text in text20_values
            for part in str(text or "").split(",")
        }

        def pick(value: str) -> str:
            return value if _normalize(value) in found else ""

        return {
            SOCIAL_INVITE_PROPERTY: pick(SOCIAL_INVITE_VALUE),
            FINREP_INVITE_PROPERTY: pick(FINREP_INVITE_VALUE),
            # HubSpot multi-select checkboxes take semicolon-separated values.
            THF_SERVICE_EDUCATION_PROPERTY: ";".join(filter(None, map(pick, THF_SERVICE_EDUCATION_VALUES))),
            THF_OFFICE_PROPERTY: ";".join(filter(None, map(pick, THF_OFFICE_VALUES))),
        }
