#!/usr/bin/env bash
# Two-minute demo of the v1 product-signal alerts on made-up data.
#   ./demo.sh          generate the data and run the alerts
#   ./demo.sh --tests  also run the alert tests first
set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" == "--tests" ]]; then
  uv run pytest -q tests/test_alerts.py
fi

uv run pql-scorer generate-alerts-data --out data/alerts
echo
uv run pql-scorer alerts --data data/alerts
