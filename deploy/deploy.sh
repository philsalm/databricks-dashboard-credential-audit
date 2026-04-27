#!/usr/bin/env bash
#
# One-shot deploy of the Dashboard Credential Audit pattern into a Databricks workspace.
#
# Prerequisites:
#   - databricks CLI v0.220+ installed and authenticated for the target workspace
#   - A SQL warehouse running (or that can be auto-started) in the workspace
#   - Permission to create UC tables, notebooks, dashboards, and alerts v2
#
# Usage:
#   ./deploy.sh <profile> <catalog> <schema> <warehouse_id>
#
# Example:
#   ./deploy.sh prod main governance b47eea5875049fba

set -euo pipefail

PROFILE="${1:?profile required}"
CATALOG="${2:?catalog required}"
SCHEMA="${3:?schema required}"
WAREHOUSE_ID="${4:?warehouse_id required}"

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
USER_EMAIL=$(databricks current-user me --profile="$PROFILE" --output=json | python3 -c "import json,sys;print(json.load(sys.stdin)['userName'])")

echo "==> Deploying as: $USER_EMAIL"
echo "==> Target:       $CATALOG.$SCHEMA   warehouse=$WAREHOUSE_ID"

# 1. Ensure schema exists
echo "==> Creating schema if missing"
databricks api post /api/2.0/sql/statements/ --profile="$PROFILE" --json="$(python3 -c "import json; print(json.dumps({
  'statement': f'CREATE SCHEMA IF NOT EXISTS $CATALOG.$SCHEMA',
  'warehouse_id': '$WAREHOUSE_ID',
  'wait_timeout': '30s',
}))")" >/dev/null

# 2. Upload the audit notebook
NOTEBOOK_PATH="/Users/$USER_EMAIL/dashboard_credential_audit"
echo "==> Importing notebook to $NOTEBOOK_PATH"
databricks workspace import "$NOTEBOOK_PATH" \
    --file "$REPO_ROOT/notebooks/dashboard_credential_audit.py" \
    --format SOURCE --language PYTHON --overwrite --profile="$PROFILE"

# 3. Run the notebook once to populate the table
echo "==> Running the notebook once to seed the table"
RUN_PAYLOAD=$(python3 -c "import json; print(json.dumps({
  'run_name': 'dashboard_credential_audit initial seed',
  'tasks': [{
    'task_key': 'audit',
    'notebook_task': {
      'notebook_path': '$NOTEBOOK_PATH',
      'base_parameters': {
        'output_catalog': '$CATALOG',
        'output_schema':  '$SCHEMA',
        'output_table':   'dashboard_credential_audit'
      }
    }
  }]
}))")
RUN_ID=$(databricks api post /api/2.1/jobs/runs/submit --profile="$PROFILE" --json="$RUN_PAYLOAD" | python3 -c "import json,sys;print(json.load(sys.stdin)['run_id'])")
echo "    initial-run id: $RUN_ID (continuing without waiting)"

# 4. Build the dashboard JSON for this catalog/schema and create the dashboard
echo "==> Creating Lakeview dashboard"
SERIALIZED=$(python3 "$REPO_ROOT/dashboard/build_dashboard.py" "$CATALOG" "$SCHEMA")
DASHBOARD_PAYLOAD=$(python3 -c "import json,os;print(json.dumps({
  'display_name': 'Dashboard Credential Audit (HIPAA Minimum Necessary)',
  'warehouse_id': '$WAREHOUSE_ID',
  'parent_path':  '/Users/$USER_EMAIL',
  'serialized_dashboard': os.environ['SERIALIZED']
}))" SERIALIZED="$SERIALIZED")
DASH_ID=$(databricks api post /api/2.0/lakeview/dashboards --profile="$PROFILE" --json="$DASHBOARD_PAYLOAD" | python3 -c "import json,sys;print(json.load(sys.stdin)['dashboard_id'])")
echo "    dashboard_id: $DASH_ID"

# 5. Create the alert from the template (substituting catalog/schema/warehouse/email)
echo "==> Creating SQL Alert"
ALERT_PAYLOAD=$(python3 -c "
import json
t = json.load(open('$REPO_ROOT/alert/alert_template.json'))
t['warehouse_id'] = '$WAREHOUSE_ID'
t['query_text']   = t['query_text'].replace('REPLACE_CATALOG', '$CATALOG').replace('REPLACE_SCHEMA', '$SCHEMA')
t['parent_path']  = '/Users/$USER_EMAIL'
print(json.dumps(t))
")
ALERT_ID=$(databricks alerts-v2 create-alert --json "$ALERT_PAYLOAD" --profile="$PROFILE" -o json | python3 -c "import json,sys;print(json.load(sys.stdin)['id'])")
echo "    alert_id: $ALERT_ID"

cat <<EOF

Deployment complete.

Notebook:  $NOTEBOOK_PATH
Dashboard: $DASH_ID
Alert:     $ALERT_ID
Table:     $CATALOG.$SCHEMA.dashboard_credential_audit

Next steps:
  1. Schedule the notebook as a Databricks Job (daily, before the alert fires).
  2. Add notification destinations (Slack, email, PagerDuty) to the alert via the UI
     or alerts-v2 API. Alerts created without subscriptions will trigger but won't
     notify anyone.
  3. Optional: configure your workspace to disable the embedded-credentials option
     entirely. Contact your Databricks account team.
EOF
