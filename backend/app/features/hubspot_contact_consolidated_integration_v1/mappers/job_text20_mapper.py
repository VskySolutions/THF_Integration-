"""Map engagement text20 and Specification 4 values to HubSpot properties."""

from collections.abc import Iterable
from typing import Any

SOCIAL_INVITE_PROPERTY = "client_social_invite"
FINREP_INVITE_PROPERTY = "invite_to_finrep"
THF_SERVICE_EDUCATION_PROPERTY = "thf_service_education"
THF_OFFICE_PROPERTY = "thf_office"
MARKET_PROPERTY = "market"

SOCIAL_INVITE_VALUE = "Tax Event"
FINREP_INVITE_VALUE = "FINREP Conference"
THF_SERVICE_EDUCATION_VALUES = ("Tax", "Audit-Insurance", "Audit-NFP", "CAS", "GCS")
THF_OFFICE_VALUES = ("Lakeland", "Dade City", "Panama City-Bay County", "Tallahassee", "TAMPA")
MARKET_VALUES = ("-","DDC","LKL","PCB","TLH","TPA")


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


class JobText20Mapper:
    @staticmethod
    def properties(text20_values: Iterable[Any], market_values: Iterable[Any]) -> dict[str, str]:
        """Return all five properties; empty values clear HubSpot.

        `market` comes from the jobs' specification4name; the rest from text20.
        """
        found = {
            _normalize(part)
            for text in text20_values
            for part in str(text or "").split(",")
        }
        market_found = {
            _normalize(part)
            for text in market_values
            for part in str(text or "").split(",")
        }

        def pick(value: str) -> str:
            return value if _normalize(value) in found else ""

        def pick_market(value: str) -> str:
            return value if _normalize(value) in market_found else ""

        return {
            SOCIAL_INVITE_PROPERTY: pick(SOCIAL_INVITE_VALUE),
            FINREP_INVITE_PROPERTY: pick(FINREP_INVITE_VALUE),
            # HubSpot multi-select checkboxes take semicolon-separated values.
            THF_SERVICE_EDUCATION_PROPERTY: ";".join(filter(None, map(pick, THF_SERVICE_EDUCATION_VALUES))),
            THF_OFFICE_PROPERTY: ";".join(filter(None, map(pick, THF_OFFICE_VALUES))),
            MARKET_PROPERTY: ";".join(filter(None, map(pick_market, MARKET_VALUES))),
        }
