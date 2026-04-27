# Databricks Dashboard Credential Audit

A drop-in detective control for Databricks workspaces that flags Lakeview (AI/BI) dashboards published with **embedded credentials** ("run as owner"). For HIPAA-covered organizations and any workspace handling sensitive data, embedded-credential dashboards bypass per-user access control — anyone who can view the dashboard runs queries as the owner, regardless of their own grants.

This pattern was originally built for a healthcare customer to satisfy the HIPAA Privacy Rule's [Minimum Necessary Standard](https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-C/part-164/subpart-E/section-164.514#p-164.514(d)) (45 CFR § 164.502(b), implementation specification at § 164.514(d)(2)), but the same concern applies to anyone who needs row/column-level access control to actually reach the user.

## What it does

A daily scan of every dashboard in the workspace, persisted to a Delta table, surfaced in a Lakeview compliance dashboard, and watched by a SQL Alert that fires the moment a risky dashboard appears.

```
                   ┌──────────────────────────────┐
   daily Job  ───▶ │ dashboard_credential_audit   │  scans all dashboards via the
                   │           notebook           │  Lakeview REST API; reads each
                   └──────────────┬───────────────┘  dashboard's published state
                                  ▼
                   ┌──────────────────────────────┐
                   │ <catalog>.<schema>.           │  one row per dashboard per scan
                   │ dashboard_credential_audit    │  (history kept for trending)
                   └──────────────┬───────────────┘
                                  │
                   ┌──────────────┴───────────────┐
                   ▼                              ▼
        ┌──────────────────────┐       ┌──────────────────────┐
        │  Lakeview compliance │       │  Alerts v2 trigger    │
        │      dashboard       │       │  on risky_count > 0   │
        └──────────────────────┘       └──────────────────────┘
```

## What's in the repo

```
.
├── notebooks/
│   └── dashboard_credential_audit.py   # the scanner notebook
├── dashboard/
│   └── build_dashboard.py              # generates Lakeview dashboard JSON for a catalog/schema
├── alert/
│   └── alert_template.json             # Alerts v2 payload template
├── deploy/
│   └── deploy.sh                       # one-shot installer
├── LICENSE
└── README.md
```

## Quick start

Prerequisites:
- Databricks CLI v0.220+ authenticated for the target workspace (`databricks auth login --profile <profile>`)
- A SQL warehouse in the workspace (note the warehouse ID)
- Permission to create UC tables, notebooks, dashboards, and alerts v2

Run the installer:

```bash
git clone https://github.com/philsalm/databricks-dashboard-credential-audit.git
cd databricks-dashboard-credential-audit
./deploy/deploy.sh <profile> <catalog> <schema> <warehouse_id>
```

Example:

```bash
./deploy/deploy.sh prod main governance b47eea5875049fba
```

That installs the notebook, runs it once to seed the Delta table, creates the compliance dashboard, and creates the alert. URLs and IDs print at the end.

## How it works under the hood

### The scan (notebook)

`notebooks/dashboard_credential_audit.py` is a Python notebook designed to run on serverless compute. It uses the workspace's notebook context to grab an API URL and token, then walks `/api/2.0/lakeview/dashboards` and calls `/api/2.0/lakeview/dashboards/{id}/published` for each one. The published response includes the `embed_credentials` boolean — that's the field that determines run-as-owner vs run-as-viewer.

Each scan appends a snapshot to the configured Delta table:

| Column | Notes |
|---|---|
| `scan_time` | UTC timestamp of the scan |
| `dashboard_id` / `display_name` / `path` / `lifecycle_state` | dashboard metadata |
| `is_published` | `true` if the dashboard has a published revision |
| `embed_credentials` | **the field that matters** |
| `published_warehouse_id` / `revision_create_time` | published-revision metadata |
| `error` | populated if the API call failed |

Notebook configuration uses widgets so the same notebook works in any workspace:

| Widget | Default | What it does |
|---|---|---|
| `output_catalog` | `main` | UC catalog where the table lives |
| `output_schema` | `default` | UC schema where the table lives |
| `output_table` | `dashboard_credential_audit` | table name |

### The dashboard

`dashboard/build_dashboard.py` builds a small Lakeview dashboard JSON — three counters (Total / Published / Risky), a daily trend line, and a table of risky dashboards in the latest scan. It takes the catalog and schema as args, so the dashboard's queries point at the right table for the workspace.

### The alert

`alert/alert_template.json` is an [Alerts v2](https://docs.databricks.com/aws/en/sql/user/alerts/) payload that runs the same risky-count query and fires when the count exceeds 0. The deploy script substitutes the catalog/schema/warehouse/owner before creating it.

**Alert subscriptions are not pre-configured.** The alert will fire and update its `state` to `TRIGGERED`, but no one gets notified until you add subscriptions. Do that via the workspace UI (Alerts → Subscribers) or the alerts v2 API. Subscriptions can be email, Slack, or any [notification destination](https://docs.databricks.com/aws/en/admin/workspace-settings/notification-destinations) configured for the workspace.

## After deploying

1. **Schedule the notebook as a Databricks Job** — the deploy script runs it once for the initial seed, but you need a recurring schedule to keep the table fresh. Daily at midnight workspace-time, or before the alert's evaluation time, is a reasonable default.
2. **Add alert subscriptions** so the trigger reaches a human.
3. **Decide on a remediation path.** When a risky dashboard is found, the owner can republish with `embed_credentials=false` from the UI, or via:
   ```bash
   databricks api post /api/2.0/lakeview/dashboards/<dashboard_id>/published \
     --json='{"embed_credentials": false}'
   ```
   For at-scale remediation across many dashboards, wrap that in a loop driven by the Delta table's risky list.
4. **Consider a preventive control too.** Workspace admins can request that the embedded-credentials option be disabled at the workspace level by Databricks support — that removes the foot-gun entirely. Belt-and-suspenders alongside this detective control.

## Caveats

- **Lakeview only.** Legacy SQL dashboards (Redash) have a similar `run_as_role` concept but use a different API; they're not covered here.
- **System-table change detection is a fallback, not the primary signal.** `system.access.audit` does capture publish events with the `embed_credentials` flag in `request_params`, so query #5 in the notebook joins to it for "who published this and when." But the *current* state must come from the API — system tables alone won't give you a complete inventory.
- **Notebook runs as you.** When run as a Job, it uses the run-as principal's token. Make sure that principal can list every dashboard in the workspace; otherwise some are silently skipped (the API doesn't return dashboards the caller can't see).
- **The `dashboard_credential_audit` table accumulates one row per dashboard per scan.** A daily scan over 1,000 dashboards adds ~365K rows/year — small, but you may want to add a retention policy if your fleet is large.

## Why this matters (the HIPAA framing)

§ 164.514(d)(2) requires covered entities to identify which workforce members need PHI access, define the categories of PHI each role can see, and **make reasonable efforts to limit access accordingly**. A dashboard with `embed_credentials=true` grants the owner's PHI scope to every viewer, which directly violates that limit. The detective control in this repo + a remediation workflow + the optional preventive control (disable at workspace level) form a complete answer.

For non-healthcare workloads, the same control maps to PCI-DSS least-privilege requirements, SOX role-based access, and any internal data-classification policy that depends on per-user authorization.

## License

Apache 2.0 — see [LICENSE](LICENSE).

## Disclaimer

This is a community-contributed pattern. It is not an official Databricks product and is not maintained by Databricks. Test in a non-production workspace before relying on it for compliance attestation, and have your security team review the implementation against your specific policies.
