# SAP Concur to Maconomy vendor sync

The integration creates Maconomy vendor cards for approved SAP Concur vendors.
It matches Concur `VendorCode` to Maconomy `vendornumber` and skips vendors that
already exist. Both API routes require an API key and an active vendor
integration.

```mermaid
flowchart TD
    subgraph Batch["Scheduled batch"]
        B0["Scheduler runs vendor sync before invoice sync"]
        B0 --> B1["POST /sync-vendors-sap-maconomy<br/>Generate request ID and fetch all approved Concur vendor pages"]
        B1 -->|Fetch error| B502["Log batch failure and return HTTP 502"]
        B1 -->|No approved vendors| BEmpty["Log SKIPPED and return an empty list"]
        B1 -->|Vendors found| B2["Authenticate to Maconomy<br/>Read existing vendors through paginated vendorcard/filter"]
        B2 -->|Pre-check error| BFail["Log FAILED per vendor and return HTTP 502"]
        B2 -->|Success| B3["Build the existing vendornumber set"]
        B3 --> BSkip["Log SKIPPED for existing vendor codes"]
        BSkip --> B4{"Any missing vendors left to process?"}
        B4 -->|No| BResult["Return the vendor results"]
    end

    subgraph Retry["Single-vendor retry"]
        R0["POST /retry-vendor-sync<br/>Generate request ID and validate vendor_code"]
        R0 -->|Blank code| R400["Return HTTP 400"]
        R0 -->|Valid code| R1["Fetch approved Concur vendor by code"]
        R1 -->|Fetch error| R502["Log FAILED and return HTTP 502"]
        R1 -->|No approved match| R404["Log FAILED and return HTTP 404"]
        R1 -->|Vendor found| R2["Authenticate to Maconomy<br/>Filter vendorcard by exact vendornumber"]
        R2 -->|Pre-check error| R502
        R2 -->|Already exists| RSkip["Log and return SKIPPED"]
    end

    B4 -->|Yes, process next vendor| C1
    R2 -->|Missing| C1

    subgraph Create["Shared Maconomy vendor creation"]
        C1["Load and cache country names on demand"]
        C1 --> C2["Validate VendorCode and VendorName<br/>Map Concur fields and Maconomy defaults"]
        C2 --> C3["Open a vendorcard instance and initialize the card"]
        C3 --> C4["Overlay mapped fields on initialized values<br/>Submit with the Maconomy concurrency token"]
    end

    C4 -->|Created| OK["Attempt to save the vendor mapping and log SUCCESS<br/>Batch inserts, retry inserts or updates"]
    Create -->|Create error| Fail["Attempt to log FAILED for this vendor"]
    OK --> Result{"Which request?"}
    Fail --> Result
    Result -->|Batch, add vendor result| B4
    Result -->|Retry| RResult["Return SUCCESS or FAILED for the vendor"]
```

## Code review guide

| Step | What to follow | Source |
| --- | --- | --- |
| Scheduler and entry points | The scheduler runs vendor sync before invoice sync. The API routes generate a request ID for the batch or retry. | [Scheduler](../../app/features/schedular_services/scheduler.py#L171), [vendor routes](../../app/features/sap_concur_vendor_integration/routers/sap_concur_vendors.py#L94) |
| Concur discovery | The batch follows `NextPage` until it has the complete approved list. Retry filters approved vendors by the requested code. | [Concur vendor service](../../app/features/sap_concur_vendor_integration/services/sap_concur_services.py#L146) |
| Maconomy pre-check and create | The batch reads existing vendor numbers by page. Retry uses an exact vendor number filter. Both use the same vendor card creation workflow. | [Maconomy vendor service](../../app/features/sap_concur_vendor_integration/services/maconomy_services.py#L197) |
| Field mapping | Check how contact and address fields, tax ID, currency, payment mode, parent vendor, and country are assigned. | [Vendor card mapper](../../app/features/sap_concur_vendor_integration/mappers/maconomy_vendor_mapper.py#L38) |
| Retry and persistence | An existing vendor is skipped before the mapping write, so retry leaves a missing mapping unresolved when the vendor already exists. A successful retry creation attempts to insert or update the mapping. | [Retry workflow](../../app/features/sap_concur_vendor_integration/services/retry_vendor_sync_service.py#L140), [mapping service](../../app/features/sap_concur_vendor_integration/services/vendor_mapping_service.py#L22), [integration logging](../../app/features/sap_concur_vendor_integration/services/integration_log_service.py#L16) |

The batch builds its create list from the initial Maconomy snapshot. Duplicate
codes in the incoming batch can therefore reach the create call more than
once. A Maconomy vendor can also be created successfully while the local
mapping or log write fails. The batch uses action `CREATE` for its log rows,
retry uses `RETRY_CREATE`, and the request ID groups the rows for an execution.
