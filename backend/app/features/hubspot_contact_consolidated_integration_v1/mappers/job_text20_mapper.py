"""Map engagement text20 values to HubSpot Company properties."""

from collections.abc import Iterable
from typing import Any

SOCIAL_INVITE_PROPERTY = "client_social_invite"
FINREP_INVITE_PROPERTY = "invite_to_finrep"
INDUSTRY_PROPERTY = "custom_thf_industry"

SOCIAL_INVITE_VALUE = "Tax Event"
FINREP_INVITE_VALUE = "FINREP Conference"
INDUSTRY_VALUES = ("Tax", "Audit-Insurance", "Audit-NFP", "CAS")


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
            INDUSTRY_PROPERTY: ",".join(filter(None, map(pick, INDUSTRY_VALUES))),
        }
