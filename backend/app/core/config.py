from functools import lru_cache

from pydantic import (
    AnyHttpUrl,
    Field,
    SecretStr,
    computed_field,
    field_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        validate_default=True,
    )

    # App settings
    app_name: str = "Falcon THF Integration Services"
    app_env: str
    api_v1_prefix: str = "/api/v1"
    docs_enabled: bool = True
    web_session_secret: SecretStr = SecretStr(
        "development-only-change-this-session-secret"
    )
    web_session_https_only: bool = False
    web_session_max_age_seconds: int = Field(default=28800, ge=300)

    # Database settings
    postgres_user: str
    postgres_password: SecretStr
    postgres_host: str
    postgres_port: int = Field(
        default=5432,
        ge=1,
        le=65535,
    )
    postgres_db: str
    database_echo: bool = False

    # Comma-separated values allow key rotation without downtime.
    api_keys: SecretStr
   
    # Maconomy integration settings
    maconomy_base_url: AnyHttpUrl = AnyHttpUrl(
        "http://localhost:8080"
    )
    maconomy_shortname: str
    maconomy_username: str
    maconomy_password: SecretStr
    maconomy_vendor_payment_account_no: str = ""
    maconomy_vendor_payment_company_no: str = ""

    # Caseware Cloud integration settings
    caseware_cloud_base_url: AnyHttpUrl = AnyHttpUrl(
        "https://api.casewarecloud.com"
    )
    caseware_cloud_client_id: SecretStr
    caseware_cloud_client_secret: SecretStr
    caseware_cloud_language: str = "en"

    # CCH
    cch_axcess_url: AnyHttpUrl = AnyHttpUrl(
        "https://sandboxworkflow.cchaxcess.com"
    )
    cch_axcess_api_key: SecretStr
    cch_axcess_user_name: str
    cch_axcess_password: SecretStr

    # Paycor integration settings
    paycor_base_url: AnyHttpUrl = AnyHttpUrl(
        "https://apis-sandbox.paycor.com"
    )
    paycor_client_id: SecretStr
    paycor_client_secret: SecretStr
    paycor_refresh_token: SecretStr
    paycor_subscription_key: SecretStr
    paycor_legal_entity_id: str 
    paycor_tenant_id: str
    maconomy_send_name_components: bool = False

    # Paycor Live integration settings
    paycor_base_url_live: AnyHttpUrl | None = None
    paycor_client_id_live: SecretStr | None = None
    paycor_client_secret_live: SecretStr | None = None
    paycor_refresh_token_live: SecretStr | None = None
    paycor_subscription_key_live: SecretStr | None = None
    paycor_legal_entity_id_live: str | None = None
    paycor_tenant_id_live: str | None = None
    maconomy_send_name_components_live: bool = False
    
    # SAP Concur integration settings
    sap_concur_url: AnyHttpUrl = AnyHttpUrl(
        "https://us2concursolutions.com"
    )
    sap_concur_api_base_url: AnyHttpUrl = AnyHttpUrl(
        "https://us2.api.concursolutions.com"
    )
    sap_concur_client_id: SecretStr
    sap_concur_client_secret: SecretStr
    sap_concur_refresh_token: SecretStr
    sap_concur_company_id: str = "f7255b65-38e0-458f-ab3d-40856e011c0b"
    # List id of the SAP Concur list holding engagements (parents) and
    # tasks (children) for the bulk list endpoint; blank until the env
    # var is configured (manual step).
    sap_engagement_list_id: str = ""

    # HubSpot integration settings (service key auth: Bearer {HUBSPOT_SERVICE_KEY})
    hubspot_api_base_url: AnyHttpUrl = AnyHttpUrl(
        "https://api.hubapi.com"
    )
    hubspot_service_key: SecretStr = SecretStr("")

    # Schedular settings
    scheduler_enabled: bool = False
    scheduler_api_base_url: AnyHttpUrl = AnyHttpUrl(
        "http://127.0.0.1:8000"
    )
    scheduler_api_key: SecretStr
    scheduler_cch_interval_minutes: int = Field(default=5, ge=1)
    scheduler_sap_concur_interval_minutes: int = Field(default=5, ge=1)
    scheduler_sap_concur_invoice_interval_minutes: int = Field(default=5, ge=1)
    scheduler_sap_concur_employee_interval_minutes: int = Field(default=5, ge=1)
    scheduler_sap_concur_engagements_tasks_interval_minutes: int = Field(
        default=5,
        ge=1,
    )
    scheduler_sap_concur_vendor_interval_minutes: int = Field(
        default=5,
        ge=1,
    )
    scheduler_hubspot_interval_minutes: int = Field(default=5, ge=1)
    scheduler_hubspot_contact_consolidated_enabled: bool = True
    scheduler_hubspot_contact_consolidated_interval_minutes: int = Field(
        default=1,
        ge=1,
    )
    scheduler_paycor_update_interval_minutes: int = Field(
        default=5,
        ge=1,
        le=59,
    )
    scheduler_paycor_create_start_hour_et: int = Field(
        default=0,
        ge=0,
        le=23,
    )
    scheduler_paycor_timesheet_hour_et: int = Field(
        default=6,
        ge=0,
        le=23,
    )
    scheduler_paycor_timesheet_minute_et: int = Field(
        default=0,
        ge=0,
        le=59,
    )
    #with fallback
    scheduler_paycor_payroll_day: str = "15,last"
    scheduler_paycor_payroll_hour_et: int = Field(default=23, ge=0, le=23)
    scheduler_paycor_payroll_minute_et: int = Field(default=0, ge=0, le=59)
    scheduler_request_timeout_seconds: float = Field(default=600, gt=0)

    @field_validator("api_v1_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        normalized = value.rstrip("/") or "/"

        if not normalized.startswith("/"):
            raise ValueError(
                "API_V1_PREFIX must start with '/'"
            )

        return normalized

    @computed_field
    @property
    def database_url(self) -> str:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=(
                self.postgres_password.get_secret_value()
            ),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    @computed_field
    @property
    def maconomy_url(self) -> str:
        return str(
            self.maconomy_base_url
        ).rstrip("/")

    @computed_field
    @property
    def caseware_cloud_url(self) -> str:
        return str(self.caseware_cloud_base_url).rstrip("/")

    
    @computed_field
    @property
    def paycor_url(self) -> str:
        return str(self.paycor_base_url).rstrip("/")

    @computed_field
    @property
    def hubspot_api_url(self) -> str:
        return str(self.hubspot_api_base_url).rstrip("/")

    @property
    def scheduler_api_url(self) -> str:
        return str(self.scheduler_api_base_url).rstrip("/")

    @property
    def accepted_api_keys(self) -> tuple[str, ...]:
        return tuple(
            key.strip()
            for key in (
                self.api_keys
                .get_secret_value()
                .split(",")
            )
            if key.strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
