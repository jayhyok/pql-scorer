#!/usr/bin/env bash
# About two minutes: product signals v2 on synthetic data, with local mock outputs only.
#   ./demo_v2.sh                       uses `uv run`, like demo.sh
#   PQL=.venv/bin/pql-scorer PY=.venv/bin/python ./demo_v2.sh     an existing environment, nothing installed
#   DEMO_PAUSE=3 ./demo_v2.sh          wait 3 seconds before each step (for recording)
#   DEMO_RUNS=<folder>                 parent folder for the run (default: runs)
#   DEMO_INTERNAL=1 ./demo_v2.sh       also show the re-segmentation (its checks run either way)
#   DEMO_SHORT=1 DEMO_PAUSE=8 ./demo_v2.sh   short mode for a two-minute recording: every line within 120
#                                      characters, three example messages, left-off counts by reason, and a
#                                      pause before each step and each part of step 2
#   DEMO_REQUESTS=<folder>             the folder with requests.csv and enrichment.csv (default: the 10 in
#                                      demo/v2_requests_10; demo/v2_requests has all 20)
#   DEMO_COLOR=1 or 0                  force color on or off (default: only in a terminal, and not with NO_COLOR)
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
REQUESTS_DIR="${DEMO_REQUESTS:-demo/v2_requests_10}"
REQUESTS="$REQUESTS_DIR/requests.csv"
ENRICHMENT="$REQUESTS_DIR/enrichment.csv"  # synthetic lookup (display only)
EXAMPLES="Elm Partners,UnknownCo,Maple Finance"  # short mode's example messages: T01, T10 and T06
AS_OF=2026-12-15

# Color is decided once, here, from this script's own output: the commands below often print into a pipe.
case "${DEMO_COLOR:-}" in
  0 | 1) ;;
  "") if [[ -t 1 && -z "${NO_COLOR:-}" && "${TERM:-dumb}" != dumb ]]; then DEMO_COLOR=1; else DEMO_COLOR=0; fi ;;
  *) echo "error: DEMO_COLOR must be 1 or 0, not '$DEMO_COLOR'; nothing written." >&2; exit 2 ;;
esac
export DEMO_COLOR  # show.py follows it

for file in "$REQUESTS" "$ENRICHMENT"; do
  if [[ ! -f "$file" ]]; then
    echo "error: $file is missing; nothing written." >&2
    exit 1
  fi
done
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
# Colors go on last, after any wrapping, so the codes never count towards a line's width. The codes are the ones
# in src/pql_scorer/v2/color.py, plus bold blue for step headings and bold red for FAIL.
ESC=$'\033'
paint() {  # paint <code>: color every line of the input
  if [[ "$DEMO_COLOR" == 1 ]]; then sed -E "s/^( *)(.*[^ ])/\\1${ESC}[$1m\\2${ESC}[0m/"; else cat; fi
}
GREEN="38;5;34" AMBER="38;5;172" MAGENTA="38;5;206"
say_in() { local code="$1"; shift; say "$@" | paint "$code"; }
paint_checks() {  # PASS green, FAIL red; the closing count too
  if [[ "$DEMO_COLOR" == 1 ]]; then
    sed -E -e "s/^(PASS|All [0-9]+ checks passed\.)/${ESC}[${GREEN}m\\1${ESC}[0m/" \
      -e "s/^(FAIL|[0-9]+ check\(s\) failed.*|Checks not run.*)/${ESC}[1;38;5;203m\\1${ESC}[0m/"
  else
    cat
  fi
}
pause() { if short; then sleep "$PAUSE"; fi; }  # extra pauses inside a step, short mode only
step() {
  sleep "$PAUSE"
  echo
  say_in "1;38;5;75" "== $1"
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
  say "  Mock messages (email + Slack, not sent), three examples: closed lost before, new company, expansion:"
  echo
  show messages --inbound "$RUN/inbound" --accounts "$EXAMPLES"
  echo
  say "  The full message for every routed request, with the form answers, is in mock_messages.csv."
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
say_in "$MAGENTA" "  Sent to RevOps for review:"
show table "$RUN/inbound/inbound_review.csv" --cols request_id,email,reason_code,detail --labels Request,From,Why,Detail \
  --color Why=revops

step "3. Secondary alert: meaningful adoption: daily users at or above the segment's threshold (placeholders)"
say "  Thresholds by segment:"
show thresholds --config config.yaml
echo
say_in "$GREEN" "  Adoption alerts sent:"
show adoption --evaluate "$RUN/evaluate" --config config.yaml
echo
say_in "$AMBER" "  Held, not sent (an open opportunity, an Enterprise customer, or closed lost recently: the pause, a placeholder):"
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
  say_in "$MAGENTA" "  For RevOps (the AE covers another segment; nothing is reassigned):"
  show table "$RUN/reseg/evaluate/review_queue.csv" --where reason_code=owner_segment_mismatch \
    --cols subject,reason_code,detail --labels Account,Why,Detail --color Why=revops
fi

step "5. Quality checks on the outputs"
$PY -m pql_scorer.v2.checks --data "$RUN/data" --config config.yaml --evaluate "$RUN/evaluate" \
  --requests "$REQUESTS" --inbound "$RUN/inbound" --growth "$RUN/growth" --as-of "$AS_OF" --require-needs \
  | tee "$RUN/checks.txt" | wrap | paint_checks  # the saved file stays plain
echo "Re-segmented config:" >> "$RUN/checks.txt"
if [[ "${DEMO_INTERNAL:-0}" == 1 ]]; then
  echo
  echo "  Re-segmented config:"
  $PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" \
    --evaluate "$RUN/reseg/evaluate" | tee -a "$RUN/checks.txt" | wrap | paint_checks
else
  $PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" \
    --evaluate "$RUN/reseg/evaluate" >> "$RUN/checks.txt"
fi
echo
say "Done. Everything is in $RUN/"
