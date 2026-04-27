# Databricks notebook source
# MAGIC %md
# MAGIC # Dashboard Embedded Credential Audit
# MAGIC
# MAGIC Inventories every Lakeview (AI/BI) dashboard in this workspace and flags any that are published with **`embed_credentials: true`** ("run as owner").
# MAGIC
# MAGIC ### Why this matters
# MAGIC
# MAGIC `embed_credentials: true` means the dashboard runs queries using the *owner's* permissions — not the viewer's. Anyone with view access to the dashboard sees data the owner can see, regardless of their own grants. For HIPAA-regulated workloads this directly violates the **Minimum Necessary Standard** (45 CFR § 164.514(d)(2)) because it bypasses per-user PHI access control.
# MAGIC
# MAGIC ### What this notebook does
# MAGIC
# MAGIC 1. Lists every Lakeview dashboard in the workspace
# MAGIC 2. For each, reads the published state and `embed_credentials` flag
# MAGIC 3. Writes results to a Delta table for trending and alerting
# MAGIC 4. Produces a summary report of risky dashboards
# MAGIC
# MAGIC Run this on a schedule (daily) as a Databricks Job and add a SQL Alert when `embed_credentials_count > 0`.

# COMMAND ----------

# MAGIC %md
# MAGIC ## Configuration
# MAGIC
# MAGIC Adjust the output catalog/schema if you want results written somewhere other than `main.default`.

# COMMAND ----------

dbutils.widgets.text("output_catalog", "main")
dbutils.widgets.text("output_schema",  "default")
dbutils.widgets.text("output_table",   "dashboard_credential_audit")

OUTPUT_CATALOG = dbutils.widgets.get("output_catalog")
OUTPUT_SCHEMA  = dbutils.widgets.get("output_schema")
OUTPUT_TABLE   = dbutils.widgets.get("output_table")
FULL_TABLE     = f"{OUTPUT_CATALOG}.{OUTPUT_SCHEMA}.{OUTPUT_TABLE}"

spark.sql(f"CREATE SCHEMA IF NOT EXISTS {OUTPUT_CATALOG}.{OUTPUT_SCHEMA}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 1) Enumerate dashboards and read published state

# COMMAND ----------

import requests
from datetime import datetime, timezone
from dateutil import parser as dateparser

ctx = dbutils.notebook.entry_point.getDbutils().notebook().getContext()
HOST  = ctx.apiUrl().get()
TOKEN = ctx.apiToken().get()
HEADERS = {"Authorization": f"Bearer {TOKEN}"}

def list_dashboards():
    page_token = None
    while True:
        params = {"page_size": 100}
        if page_token:
            params["page_token"] = page_token
        r = requests.get(f"{HOST}/api/2.0/lakeview/dashboards", headers=HEADERS, params=params)
        r.raise_for_status()
        data = r.json()
        for d in data.get("dashboards", []):
            yield d
        page_token = data.get("next_page_token")
        if not page_token:
            break

def get_published(dash_id):
    r = requests.get(f"{HOST}/api/2.0/lakeview/dashboards/{dash_id}/published", headers=HEADERS)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()

def parse_ts(s):
    if not s:
        return None
    try:
        return dateparser.isoparse(s)
    except Exception:
        return None

rows = []
scan_time = datetime.now(timezone.utc)

for d in list_dashboards():
    record = {
        "scan_time":             scan_time,
        "dashboard_id":          d.get("dashboard_id"),
        "display_name":          d.get("display_name"),
        "path":                  d.get("path"),
        "lifecycle_state":       d.get("lifecycle_state"),
        "create_time":           parse_ts(d.get("create_time")),
        "update_time":           parse_ts(d.get("update_time")),
        "draft_warehouse_id":    d.get("warehouse_id"),
        "is_published":          False,
        "embed_credentials":     None,
        "published_warehouse_id": None,
        "revision_create_time":  None,
        "error":                 None,
    }
    try:
        p = get_published(d["dashboard_id"])
        if p is not None:
            record["is_published"]           = True
            record["embed_credentials"]      = bool(p.get("embed_credentials"))
            record["published_warehouse_id"] = p.get("warehouse_id")
            record["revision_create_time"]   = parse_ts(p.get("revision_create_time"))
    except Exception as e:
        record["error"] = str(e)
    rows.append(record)

print(f"Scanned {len(rows)} dashboards")
print(f"Published:                 {sum(1 for r in rows if r['is_published'])}")
print(f"With embedded credentials: {sum(1 for r in rows if r['embed_credentials'] is True)}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 2) Persist to Delta
# MAGIC
# MAGIC Each scan appends a snapshot, so you can trend the count of risky dashboards over time.

# COMMAND ----------

import pandas as pd
from pyspark.sql.types import (
    StructType, StructField, StringType, BooleanType, TimestampType
)

schema = StructType([
    StructField("scan_time",              TimestampType()),
    StructField("dashboard_id",           StringType()),
    StructField("display_name",           StringType()),
    StructField("path",                   StringType()),
    StructField("lifecycle_state",        StringType()),
    StructField("create_time",            TimestampType()),
    StructField("update_time",            TimestampType()),
    StructField("draft_warehouse_id",     StringType()),
    StructField("is_published",           BooleanType()),
    StructField("embed_credentials",      BooleanType()),
    StructField("published_warehouse_id", StringType()),
    StructField("revision_create_time",   TimestampType()),
    StructField("error",                  StringType()),
])

df = spark.createDataFrame(pd.DataFrame(rows), schema=schema)

(df.write
   .mode("append")
   .option("mergeSchema", "true")
   .saveAsTable(FULL_TABLE))

print(f"Appended {df.count()} rows to {FULL_TABLE}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 3) Risky dashboards — current scan
# MAGIC
# MAGIC The list of dashboards that need attention. Each row violates HIPAA Minimum Necessary if it touches PHI.

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT
# MAGIC   dashboard_id,
# MAGIC   display_name,
# MAGIC   path,
# MAGIC   published_warehouse_id,
# MAGIC   revision_create_time
# MAGIC FROM ${output_catalog}.${output_schema}.${output_table}
# MAGIC WHERE scan_time = (SELECT MAX(scan_time) FROM ${output_catalog}.${output_schema}.${output_table})
# MAGIC   AND embed_credentials = true
# MAGIC ORDER BY revision_create_time DESC NULLS LAST;

# COMMAND ----------

# MAGIC %md
# MAGIC ## 4) Trend: risky dashboard count over time
# MAGIC
# MAGIC Use this for the compliance dashboard. The count should trend toward zero.

# COMMAND ----------

# MAGIC %sql
# MAGIC SELECT
# MAGIC   DATE(scan_time)                                                AS scan_date,
# MAGIC   COUNT(*)                                                       AS total_dashboards,
# MAGIC   SUM(CASE WHEN is_published THEN 1 ELSE 0 END)                  AS published_dashboards,
# MAGIC   SUM(CASE WHEN embed_credentials = true THEN 1 ELSE 0 END)      AS risky_dashboards
# MAGIC FROM ${output_catalog}.${output_schema}.${output_table}
# MAGIC GROUP BY 1
# MAGIC ORDER BY 1;

# COMMAND ----------

# MAGIC %md
# MAGIC ## 5) Cross-reference with audit logs — who published with embedded credentials?
# MAGIC
# MAGIC Joins the inventory to `system.access.audit` to identify *who* last published each risky dashboard. Useful for outreach ("hi $owner, your dashboard is set to run as owner — please republish as run-as-viewer").
# MAGIC
# MAGIC Note: `system.access.audit` retains the request payload that includes the `embed_credentials` flag at publish time. The request_params shape is service-specific; this query handles the common case.

# COMMAND ----------

# MAGIC %sql
# MAGIC WITH risky AS (
# MAGIC   SELECT dashboard_id, display_name
# MAGIC   FROM ${output_catalog}.${output_schema}.${output_table}
# MAGIC   WHERE scan_time = (SELECT MAX(scan_time) FROM ${output_catalog}.${output_schema}.${output_table})
# MAGIC     AND embed_credentials = true
# MAGIC ),
# MAGIC publish_events AS (
# MAGIC   SELECT
# MAGIC     event_time,
# MAGIC     user_identity.email                                         AS published_by,
# MAGIC     COALESCE(request_params.dashboard_id, request_params.id)    AS dashboard_id,
# MAGIC     request_params.embed_credentials                            AS embed_credentials_at_publish,
# MAGIC     ROW_NUMBER() OVER (
# MAGIC       PARTITION BY COALESCE(request_params.dashboard_id, request_params.id)
# MAGIC       ORDER BY event_time DESC
# MAGIC     ) AS rn
# MAGIC   FROM system.access.audit
# MAGIC   WHERE service_name = 'lakeviewDashboards'
# MAGIC     AND action_name  = 'publishDashboard'
# MAGIC     AND event_date >= CURRENT_DATE() - INTERVAL 365 DAYS
# MAGIC )
# MAGIC SELECT
# MAGIC   r.dashboard_id,
# MAGIC   r.display_name,
# MAGIC   p.published_by,
# MAGIC   p.event_time AS last_published_at,
# MAGIC   p.embed_credentials_at_publish
# MAGIC FROM risky r
# MAGIC LEFT JOIN publish_events p
# MAGIC   ON r.dashboard_id = p.dashboard_id
# MAGIC  AND p.rn = 1
# MAGIC ORDER BY p.event_time DESC NULLS LAST;

# COMMAND ----------

# MAGIC %md
# MAGIC ## Operationalizing this
# MAGIC
# MAGIC 1. **Schedule** this notebook as a Databricks Job, daily.
# MAGIC 2. **Alert** with a SQL Alert on the trend query: notify when `risky_dashboards > 0` in the latest scan.
# MAGIC 3. **Remediate** by republishing offending dashboards with `embed_credentials=false` (the dashboard's owner does this from the UI, or via `w.lakeview.publish(dashboard_id, embed_credentials=False)`). For at-scale remediation, Databricks can supply a bulk-republish reference script.
# MAGIC 4. **Prevent** by requesting that the embedded-credentials option be disabled at the workspace level — talk to your Databricks account team.
