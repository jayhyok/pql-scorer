#!/usr/bin/env bash
# About two minutes: product signals v2 on synthetic data, with local mock outputs only.
#   ./demo_v2.sh                       uses `uv run`, like demo.sh
#   PQL=.venv/bin/pql-scorer PY=.venv/bin/python ./demo_v2.sh     an existing environment, nothing installed
#   DEMO_PAUSE=3 ./demo_v2.sh          wait 3 seconds before each step (for recording)
#   DEMO_RUNS=<folder>                 parent folder for the run (default: runs)
#   DEMO_INTERNAL=1 ./demo_v2.sh       also show the re-segmentation (its checks run either way)
#   DEMO_SHORT=1 DEMO_PAUSE=8 ./demo_v2.sh   short mode for a two-minute recording: every line within 120
#                                      characters, three full mock messages, left-off counts by reason, and a
#                                      pause before each step and each part of step 2
# Every run writes to a new folder, runs/demo-v2-<date-time>/, and never replaces one. All rule values are
# the placeholders in config.yaml, not Wispr policy. No live CRM, enrichment or email.
set -euo pipefail
cd "$(dirname "$0")"

PQL="${PQL:-uv run pql-scorer}"
PY="${PY:-uv run python}"
PAUSE="${DEMO_PAUSE:-0}"
SHORT="${DEMO_SHORT:-0}"
WIDTH=120  # short mode: no printed line is wider than this
RUNS="${DEMO_RUNS:-runs}"
RUN="$RUNS/demo-v2-$(date +%Y%m%d-%H%M%S)"
REQUESTS=demo/v2_requests/requests.csv
ENRICHMENT=demo/v2_requests/enrichment.csv  # synthetic lookup (display only)
AS_OF=2026-12-15

if [[ -e "$RUN" ]]; then
  echo "error: $RUN already exists; nothing written." >&2
  exit 1
fi
mkdir -p "$RUNS"
mkdir "$RUN"

short() { [[ "$SHORT" == 1 ]]; }
if short; then
  show() { $PY -m pql_scorer.v2.show --max-width "$WIDTH" "$@"; }
else
  show() { $PY -m pql_scorer.v2.show "$@"; }
fi
wrap() { if short; then fold -s -w "$WIDTH" | sed 's/ *$//'; else cat; fi; }  # short mode: break at spaces
say() { echo "$@" | wrap; }
pause() { if short; then sleep "$PAUSE"; fi; }  # extra pauses inside a step, short mode only
step() {
  sleep "$PAUSE"
  echo
  say "== $1"
  echo
}
quiet() { "$@" >> "$RUN/commands.log"; }  # each command's own summary goes to the log

say "Product signals v2 demo: synthetic data, local files only. Run folder: $RUN"

step "1. Synthetic data: accounts, the AEs who cover each segment, and the segments (placeholders)"
quiet $PQL generate-v2-data --demo --out "$RUN/data"
show overview --data "$RUN/data" --config config.yaml
quiet $PQL evaluate-v2 --data "$RUN/data" --out "$RUN/evaluate"  # adoption, shown in step 3; inbound uses its counts

step "2. Primary alert: inbound stated need. Talk to Sales requests ($REQUESTS): the form options match the live form as of 2026-12-29; the stated need is taken from the form's answers (in this data, already matched to a placeholder list)"
quiet $PQL route-inbound-v2 --data "$RUN/data" --requests "$REQUESTS" --enrichment "$ENRICHMENT" --as-of "$AS_OF" \
  --out "$RUN/inbound"
say "  Submitted on the form:"
show context --inbound "$RUN/inbound" --part form
pause
echo
say "  Looked up (synthetic, no real lookups; links are in the mock messages and request_context.csv):"
show context --inbound "$RUN/inbound" --part lookup
pause
echo
if short; then
  say "  Routed to an AE (known contact, a domain only one account claims, round robin, or a new company):"
  show inbound --inbound "$RUN/inbound" --no-message
  pause
  echo
  say "  Mock messages (email + Slack, not sent), three examples: a closed-lost account, a new company by round robin, expansion:"
  show messages --inbound "$RUN/inbound" --ids D01,D16,D09
  echo
  say "  The other routed requests' mock messages are in mock_messages.csv."
  pause
else
  say "  Routed to an AE (known contact, a domain only one account claims, round robin, or a new company), with the mock message:"
  show inbound --inbound "$RUN/inbound"
fi
echo
say "  Already have an owner (no AE routing, round robin, alert or mock message):"
show owned --inbound "$RUN/inbound"
echo
say "  Sent to Support (not Sales):"
show table "$RUN/inbound/support.csv" --cols request_id,requester_name,email,other_text \
  --labels Request,Requester,Email,"Other (text)"
echo
say "  Sent to RevOps for review:"
show table "$RUN/inbound/inbound_review.csv" --cols request_id,email,reason_code,detail --labels Request,From,Why,Detail

step "3. Secondary alert: meaningful adoption: daily users at or above the segment's threshold (placeholders)"
say "  Thresholds by segment:"
show thresholds --config config.yaml
echo
say "  Adoption alerts sent:"
show adoption --evaluate "$RUN/evaluate" --config config.yaml
echo
say "  Held, not sent (an open opportunity, an Enterprise customer, or closed lost recently: the pause, a placeholder):"
show held --evaluate "$RUN/evaluate"

step "4. Warm outbound: high-fit accounts (at least half of their segment's top size; Strategic has no minimum) growing via self-serve, that sales can help convert sooner to enterprise plan (never an alert)"
quiet $PQL growth-list-v2 --data "$RUN/data" --inbound "$RUN/inbound" --out "$RUN/growth"
say "  High-fit size minimums by segment (half the segment's top size, a placeholder; Strategic has no top size):"
show sizes --config config.yaml
echo
say "  This week's list (growth compared over the last 90 days at most; accounts with an alert in the same run are left off):"
show growth --growth "$RUN/growth" --data "$RUN/data"
echo
if short; then
  say "  Left off the list, by reason (one account can have more than one reason):"
  show reasons "$RUN/growth/left_off.csv"
else
  say "  Left off the list:"
  show table "$RUN/growth/left_off.csv" --cols account_id,owner_id,segment,reason --labels Account,AE,Segment,Why
fi

# Re-segmentation: an internal check, shown only with DEMO_INTERNAL=1; its quality checks always run.
mkdir "$RUN/reseg"
show set-bands --config config.yaml --out "$RUN/reseg/config.yaml" SMB=1-249 MM=250-2499
quiet $PQL evaluate-v2 --data "$RUN/data" --config "$RUN/reseg/config.yaml" --out "$RUN/reseg/evaluate"
if [[ "${DEMO_INTERNAL:-0}" == 1 ]]; then
  step "Internal: re-segmentation, SMB up to 249 and MM from 250, on the same data (config copy in the run folder)"
  show adoption --evaluate "$RUN/reseg/evaluate" --config "$RUN/reseg/config.yaml"
  echo
  echo "  For RevOps (the AE covers another segment; nothing is reassigned):"
  show table "$RUN/reseg/evaluate/review_queue.csv" --where reason_code=owner_segment_mismatch \
    --cols subject,reason_code,detail --labels Account,Why,Detail
fi

step "5. Quality checks on the outputs"
$PY -m pql_scorer.v2.checks --data "$RUN/data" --config config.yaml --evaluate "$RUN/evaluate" \
  --requests "$REQUESTS" --inbound "$RUN/inbound" --growth "$RUN/growth" --as-of "$AS_OF" --require-needs \
  | tee "$RUN/checks.txt" | wrap
echo "Re-segmented config:" >> "$RUN/checks.txt"
if [[ "${DEMO_INTERNAL:-0}" == 1 ]]; then
  echo
  echo "  Re-segmented config:"
  $PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" \
    --evaluate "$RUN/reseg/evaluate" | tee -a "$RUN/checks.txt" | wrap
else
  $PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" \
    --evaluate "$RUN/reseg/evaluate" >> "$RUN/checks.txt"
fi
echo
say "Done. Everything is in $RUN/"
