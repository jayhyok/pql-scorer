#!/usr/bin/env bash
# About two minutes: product signals v2 on synthetic data, with local mock outputs only.
#   ./demo_v2.sh                       uses `uv run`, like demo.sh
#   PQL=.venv/bin/pql-scorer PY=.venv/bin/python ./demo_v2.sh     an existing environment, nothing installed
#   DEMO_PAUSE=3 ./demo_v2.sh          wait 3 seconds before each step (for recording)
#   DEMO_RUNS=<folder>                 parent folder for the run (default: runs)
# Every run writes to a new folder, runs/demo-v2-<date-time>/, and never replaces one. All rule values are
# the placeholders in config.yaml, not Wispr policy. No live CRM, enrichment or email.
set -euo pipefail
cd "$(dirname "$0")"

PQL="${PQL:-uv run pql-scorer}"
PY="${PY:-uv run python}"
PAUSE="${DEMO_PAUSE:-0}"
RUNS="${DEMO_RUNS:-runs}"
RUN="$RUNS/demo-v2-$(date +%Y%m%d-%H%M%S)"
REQUESTS=demo/v2_requests/requests.csv
AS_OF=2026-12-15

if [[ -e "$RUN" ]]; then
  echo "error: $RUN already exists; nothing written." >&2
  exit 1
fi
mkdir -p "$RUNS"
mkdir "$RUN"

show() { $PY -m pql_scorer.v2.show "$@"; }
step() {
  sleep "$PAUSE"
  echo
  echo "== $1"
  echo
}
quiet() { "$@" >> "$RUN/commands.log"; }  # each command's own summary goes to the log

echo "Product signals v2 demo: synthetic data, local files only. Run folder: $RUN"

step "1. Synthetic data: accounts, the AEs who cover each segment, and the segments (placeholders)"
quiet $PQL generate-v2-data --out "$RUN/data"
show overview --data "$RUN/data" --config config.yaml

step "2. Adoption alert: who gets it and why"
quiet $PQL evaluate-v2 --data "$RUN/data" --out "$RUN/evaluate"
show table "$RUN/evaluate/alerts.csv" --cols account_name,owner_id,segment,reason --labels Account,AE,Segment,Why

step "3. Inbound requests ($REQUESTS)"
show table "$REQUESTS" --cols request_id,email,stated_need --labels Request,From,"Stated need"
quiet $PQL route-inbound-v2 --data "$RUN/data" --requests "$REQUESTS" --as-of "$AS_OF" --out "$RUN/inbound"
echo
echo "  Routed to the account's AE:"
show table "$RUN/inbound/routed.csv" --cols request_id,account_id,owner_id --labels Request,Account,AE
echo
echo "  Sent to a person for review:"
show table "$RUN/inbound/inbound_review.csv" --cols request_id,reason_code,detail --labels Request,Why,Detail
echo
echo "  Stated-need alerts:"
show table "$RUN/inbound/alerts.csv" --cols account_id,owner_id,segment,stated_needs \
  --labels Account,AE,Segment,"Needs (date)"

step "4. Warm outbound list: larger growing accounts sales can help convert sooner (never an alert)"
quiet $PQL growth-list-v2 --data "$RUN/data" --out "$RUN/growth"
show table "$RUN/growth/growth_list.csv" \
  --cols owner_id,segment,rank,account_id,active_people_now,change,days_compared,adoption_alert \
  --labels AE,Segment,Rank,Account,"People now",Change,"Days compared","Adoption alert"
echo
echo "  Left off the list (below_segment_minimum_size: under half its segment's max, a placeholder):"
show table "$RUN/growth/left_off.csv" --cols account_id,owner_id,segment,reason --labels Account,AE,Segment,Why

step "5. Re-segmentation: SMB up to 249 and MM from 250, on the same data (config copy in the run folder)"
mkdir "$RUN/reseg"
show set-bands --config config.yaml --out "$RUN/reseg/config.yaml" SMB=1-249 MM=250-2499
quiet $PQL evaluate-v2 --data "$RUN/data" --config "$RUN/reseg/config.yaml" --out "$RUN/reseg/evaluate"
show table "$RUN/reseg/evaluate/alerts.csv" --cols account_name,owner_id,segment,reason \
  --labels Account,AE,Segment,Why
echo
echo "  Acme for RevOps (its AE covers another segment; nothing is reassigned):"
show table "$RUN/reseg/evaluate/review_queue.csv" --where subject=A-0001 --where reason_code=owner_segment_mismatch \
  --cols subject,reason_code,detail --labels Account,Why,Detail

step "6. Quality checks on the outputs"
echo "  Default config (data, alerts, requests, growth list):"
$PY -m pql_scorer.v2.checks --data "$RUN/data" --config config.yaml --evaluate "$RUN/evaluate" \
  --requests "$REQUESTS" --inbound "$RUN/inbound" --growth "$RUN/growth" --as-of "$AS_OF" | tee "$RUN/checks.txt"
echo
echo "  Re-segmented config:"
$PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" --evaluate "$RUN/reseg/evaluate" \
  | tee -a "$RUN/checks.txt"
echo
echo "Done. Everything is in $RUN/"
