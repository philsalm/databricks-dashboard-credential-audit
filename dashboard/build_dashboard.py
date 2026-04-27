#!/usr/bin/env python3
"""
Build a Lakeview dashboard JSON spec for the dashboard_credential_audit table.

Usage:
    python3 build_dashboard.py <catalog> <schema> [<table>]

Output (stdout): the serialized dashboard JSON, ready to pass into
/api/2.0/lakeview/dashboards as `serialized_dashboard`.
"""
import json
import sys


def build(catalog: str, schema: str, table: str) -> dict:
    fqtn = f"{catalog}.{schema}.{table}"

    summary_sql = (
        f"SELECT COUNT(*) AS total_dashboards, "
        f"SUM(CASE WHEN is_published THEN 1 ELSE 0 END) AS published_dashboards, "
        f"SUM(CASE WHEN embed_credentials = true THEN 1 ELSE 0 END) AS risky_dashboards "
        f"FROM {fqtn} "
        f"WHERE scan_time = (SELECT MAX(scan_time) FROM {fqtn})"
    )
    trend_sql = (
        f"SELECT DATE(scan_time) AS scan_date, "
        f"COUNT(*) AS total_dashboards, "
        f"SUM(CASE WHEN embed_credentials = true THEN 1 ELSE 0 END) AS risky_dashboards "
        f"FROM {fqtn} "
        f"GROUP BY 1 "
        f"ORDER BY 1"
    )
    risky_sql = (
        f"SELECT dashboard_id, display_name, path, "
        f"published_warehouse_id, revision_create_time "
        f"FROM {fqtn} "
        f"WHERE scan_time = (SELECT MAX(scan_time) FROM {fqtn}) "
        f"AND embed_credentials = true "
        f"ORDER BY revision_create_time DESC NULLS LAST"
    )

    def counter(name, dataset, field, title, x):
        return {
            "widget": {
                "name": name,
                "queries": [{
                    "name": "main_query",
                    "query": {
                        "datasetName": dataset,
                        "fields": [{"name": field, "expression": f"`{field}`"}],
                        "disaggregated": True
                    }
                }],
                "spec": {
                    "version": 2,
                    "widgetType": "counter",
                    "encodings": {"value": {"fieldName": field, "displayName": title}},
                    "frame": {"showTitle": True, "title": title}
                }
            },
            "position": {"x": x, "y": 2, "width": 2, "height": 3}
        }

    return {
        "datasets": [
            {"name": "summary_ds", "displayName": "Latest scan summary", "queryLines": [summary_sql]},
            {"name": "trend_ds",   "displayName": "Risky dashboards trend", "queryLines": [trend_sql]},
            {"name": "risky_ds",   "displayName": "Risky dashboards (latest scan)", "queryLines": [risky_sql]},
        ],
        "pages": [{
            "name": "main",
            "displayName": "Compliance",
            "pageType": "PAGE_TYPE_CANVAS",
            "layout": [
                {
                    "widget": {
                        "name": "title",
                        "multilineTextboxSpec": {"lines": ["## Dashboard Embedded Credential Audit"]}
                    },
                    "position": {"x": 0, "y": 0, "width": 6, "height": 1}
                },
                {
                    "widget": {
                        "name": "subtitle",
                        "multilineTextboxSpec": {"lines": [
                            "Detective control for HIPAA Minimum Necessary "
                            "(45 CFR 164.514(d)(2)). Risky = published with "
                            "embedded credentials (run-as-owner)."
                        ]}
                    },
                    "position": {"x": 0, "y": 1, "width": 6, "height": 1}
                },
                counter("counter-total",     "summary_ds", "total_dashboards",     "Total dashboards",   0),
                counter("counter-published", "summary_ds", "published_dashboards", "Published",          2),
                counter("counter-risky",     "summary_ds", "risky_dashboards",     "Risky (embed creds)", 4),
                {
                    "widget": {
                        "name": "trend-section-header",
                        "multilineTextboxSpec": {"lines": ["### Risky dashboards over time"]}
                    },
                    "position": {"x": 0, "y": 5, "width": 6, "height": 1}
                },
                {
                    "widget": {
                        "name": "trend-chart",
                        "queries": [{
                            "name": "main_query",
                            "query": {
                                "datasetName": "trend_ds",
                                "fields": [
                                    {"name": "scan_date", "expression": "`scan_date`"},
                                    {"name": "risky_dashboards", "expression": "`risky_dashboards`"}
                                ],
                                "disaggregated": True
                            }
                        }],
                        "spec": {
                            "version": 3,
                            "widgetType": "line",
                            "encodings": {
                                "x": {"fieldName": "scan_date", "scale": {"type": "temporal"}, "displayName": "Scan date"},
                                "y": {"fieldName": "risky_dashboards", "scale": {"type": "quantitative"}, "displayName": "Risky dashboards"}
                            },
                            "frame": {"showTitle": True, "title": "Risky dashboards by day"},
                            "mark": {"colors": ["#FF3621"]}
                        }
                    },
                    "position": {"x": 0, "y": 6, "width": 6, "height": 5}
                },
                {
                    "widget": {
                        "name": "risky-section-header",
                        "multilineTextboxSpec": {"lines": ["### Risky dashboards — latest scan"]}
                    },
                    "position": {"x": 0, "y": 11, "width": 6, "height": 1}
                },
                {
                    "widget": {
                        "name": "risky-table",
                        "queries": [{
                            "name": "main_query",
                            "query": {
                                "datasetName": "risky_ds",
                                "fields": [
                                    {"name": "display_name",           "expression": "`display_name`"},
                                    {"name": "dashboard_id",           "expression": "`dashboard_id`"},
                                    {"name": "path",                   "expression": "`path`"},
                                    {"name": "published_warehouse_id", "expression": "`published_warehouse_id`"},
                                    {"name": "revision_create_time",   "expression": "`revision_create_time`"}
                                ],
                                "disaggregated": True
                            }
                        }],
                        "spec": {
                            "version": 2,
                            "widgetType": "table",
                            "encodings": {
                                "columns": [
                                    {"fieldName": "display_name",           "displayName": "Dashboard"},
                                    {"fieldName": "path",                   "displayName": "Path"},
                                    {"fieldName": "dashboard_id",           "displayName": "ID"},
                                    {"fieldName": "published_warehouse_id", "displayName": "Warehouse"},
                                    {"fieldName": "revision_create_time",   "displayName": "Last published"}
                                ]
                            },
                            "frame": {"showTitle": True, "title": "Risky dashboards"}
                        }
                    },
                    "position": {"x": 0, "y": 12, "width": 6, "height": 6}
                }
            ]
        }],
        "uiSettings": {"theme": {"widgetHeaderAlignment": "ALIGNMENT_UNSPECIFIED"}}
    }


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: build_dashboard.py <catalog> <schema> [<table>]", file=sys.stderr)
        sys.exit(1)
    catalog = sys.argv[1]
    schema  = sys.argv[2]
    table   = sys.argv[3] if len(sys.argv) > 3 else "dashboard_credential_audit"
    print(json.dumps(build(catalog, schema, table)))
