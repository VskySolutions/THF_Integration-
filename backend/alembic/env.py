from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from app.authentication.models import User  # noqa: F401
from app.features.sap_concur_integration.models import (  #noqa: F401
        SAPConcurIntegrationLog,
        SAPConcurExpensesheetExpenseReportMapping,
    )

#paycor model imort
from app.features.paycor_integration.models import (  # noqa: F401
    PaycorEmployeeMappingLog,
    EmployeeSyncExecution,
    PaycorIntegrationLog,
)
from app.core.config import get_settings
from app.db.base import Base
from app.features.exception_logs.models import ExceptionLog  # noqa: F401
from app.features.integration_services.models import IntegrationService  # noqa: F401
from app.features.maconomy_caseware_cloud_intergration.models import (  # noqa: F401
    MaconomyCasewareRequestLog,
)
from app.features.xcm_cch_axcess_integration.models import (  # noqa: F401
    XCMCCHIntegrationRunLog,
)
from app.features.sap_concur_invoice_integration.models import (  # noqa: F401
    SAPConcurInvoiceMapping,
    SAPConcurInvoiceIntegrationLog,
)
from app.features.sap_concur_invoice_integration_v2.models import (  # noqa: F401
    SAPConcurInvoiceIntegrationLogV2,
    SAPConcurInvoiceMappingV2,
)
from app.features.sap_concur_vendor_integration.models import (  # noqa: F401
    SAPConcurVendorIntegrationLog,
    SAPConcurVendorMapping,
)
from app.features.sap_concur_vendor_payment_integration.models import (  # noqa: F401
    SAPConcurVendorPaymentIntegrationLog,
    SAPConcurVendorPaymentMapping,
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

database_url = get_settings().database_url.replace(
    "+asyncpg",
    "+psycopg",
)

config.set_main_option(
    "sqlalchemy.url",
    database_url.replace("%", "%%"),
)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
