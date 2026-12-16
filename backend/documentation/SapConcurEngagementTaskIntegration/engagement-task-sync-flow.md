# Maconomy to SAP Concur engagement and task sync

Maconomy jobs become parent engagement items in the configured SAP Concur
list. Approved tasks become child items under jobs that share their Maconomy
task list. The scheduled batch and single-engagement retry both use local
mapping records to decide which items to create. Both routes require an API
key and an active integration.

```mermaid
flowchart TD
    subgraph Batch["Scheduled batch"]
        B0["POST /sync-engagements-and-tasks<br/>Generate a request ID"]
        B0 --> B1["Fetch open, non-template Maconomy jobs<br/>created yesterday or today"]
        B1 --> B2["Fetch approved tasks if the jobs have task lists"]
        B1 -->|Maconomy error| BE["Log run failure and return HTTP 502"]
        B2 -->|Maconomy error| BE
    end

    subgraph Retry["Single-engagement retry"]
        R0["POST /retry-engagement-sync<br/>Validate engagement_no and generate a request ID"]
        R0 -->|Blank code| R400["Return HTTP 400"]
        R0 -->|Valid code| R1["Fetch one open, non-template job by number<br/>Accept jobs of any creation date"]
        R1 -->|Job found| R2["Fetch approved tasks for the job's task list"]
        R1 -->|Job missing| R404["Log failure and return HTTP 404"]
        R2 -->|No approved tasks| R404
        R1 -->|Maconomy error| RE["Log failure and return HTTP 502"]
        R2 -->|Maconomy error| RE
    end

    B2 -->|Reads complete| M["Group tasks under jobs by tasklist"]
    R2 -->|Tasks found| M
    M --> D["Read local mapping pairs<br/>Engagement uses jobnumber and an empty task number<br/>Task uses jobnumber and tasknumber"]
    D --> S["Log already mapped items as SKIPPED<br/>Select unmapped engagements and tasks"]
    S --> Q{"Any items to create?"}
    Q -->|No, batch| N1["Return HTTP 400"]
    Q -->|No, retry| N2["Return HTTP 200 with SKIPPED"]
    Q -->|Yes| P["Build the Concur list payload<br/>Place all new parent items before child items"]
    P --> C["POST to Concur List v4 bulk endpoint<br/>Send sequential chunks of up to 250 items"]
    C -->|Bulk service error| F["Log selected items as FAILED<br/>Batch returns HTTP 500<br/>Retry returns HTTP 200 with FAILED"]
    C -->|Bulk result| A["Match per-item failures by shortCode and parentCode"]
    A --> W["Attempt to save mappings for successful items<br/>Log SUCCESS or FAILED per item"]
    W --> O["Batch returns the bulk result<br/>Retry returns a status and item counts"]
```

## Code review guide

| Stage | What to follow | Source |
| --- | --- | --- |
| Batch and retry entry points | The batch uses a two-day job creation window and passes a limit and offset to Maconomy. Retry uses a specific job number and accepts older jobs. | [Batch route](../../app/features/sap_concur_engagements_and_tasks_integration/routers/sap_concur_engagements_and_tasks.py#L151), [retry workflow](../../app/features/sap_concur_engagements_and_tasks_integration/services/retry_engagement_task_sync_service.py#L176) |
| Maconomy discovery | The batch defaults to one request for up to 2,000 jobs at offset zero. A single task request retrieves up to 2,000 approved tasks across the selected task lists. The request filters on `approved=true` and applies no approval date filter, despite the method's docstring. | [Job query](../../app/features/sap_concur_engagements_and_tasks_integration/services/maconomy_services.py#L129), [task query](../../app/features/sap_concur_engagements_and_tasks_integration/services/maconomy_services.py#L211) |
| Mapping and payload | Jobs and tasks are joined by `tasklist`. The job number becomes the engagement `shortCode`. Maconomy `api_tasks.taskname` becomes the task `shortCode`, and the job number becomes its `parentCode`. An already mapped parent can still receive new tasks. | [Engagement mapper](../../app/features/sap_concur_engagements_and_tasks_integration/mappers/engagement_mapper.py#L12), [Concur payload mapper](../../app/features/sap_concur_engagements_and_tasks_integration/mappers/sap_concur_mapper.py#L6) |
| Bulk write outcomes | A failed chunk in a multi-chunk request adds item-level errors to a `PARTIAL_SUCCESS` response when another chunk returns a usable result. If all chunks fail, the bulk service raises an error. | [Concur bulk service](../../app/features/sap_concur_engagements_and_tasks_integration/services/sap_concur_service.py#L178) |

The batch can create a parent without tasks. Retry returns HTTP 404 when the job
has no approved tasks. Mapping and log writes are best effort, so an item can
exist in Concur while its local mapping is missing. The request ID groups the
per-item log rows for the batch or retry.
