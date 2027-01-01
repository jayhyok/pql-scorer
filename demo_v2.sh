#!/usr/bin/env bash
# About two minutes: product signals v2 on synthetic data, with local mock outputs only.
#   ./demo_v2.sh                       uses `uv run`, like demo.sh
#   PQL=.venv/bin/pql-scorer PY=.venv/bin/python ./demo_v2.sh     an existing environment, nothing installed
#   In a terminal it is a presentation: it waits for Enter before each step and between the parts of steps 2 to 4
#   (Ctrl-D shows the rest without stopping, Ctrl-C stops). Piped output, no terminal on input, CI, or a DEMO_PAUSE
#   value (0 too) runs it unattended.
#   DEMO_PAUSE=3 ./demo_v2.sh          unattended: wait 3 seconds before each step (for recording)
#   DEMO_RUNS=<folder>                 parent folder for the run (default: runs)
#   DEMO_INTERNAL=1 ./demo_v2.sh       also show the re-segmentation (its checks run either way)
#   DEMO_SHORT=1 DEMO_PAUSE=8 ./demo_v2.sh   short mode for a two-minute recording: shorter example messages,
#                                      and a timed pause before each step and
#                                      after the main parts of step 2
#   DEMO_REQUESTS=<folder>             the folder with requests.csv and enrichment.csv (default: the 11 examples
#                                      in demo/v2_requests_11; demo/v2_requests has 20 with the live form's fields)
#   DEMO_COLOR=1 or 0                  force color on or off (default: only in a terminal, and not with NO_COLOR)
# The demo's "today" is 2026-12-31: every command uses a copy of config.yaml in the run folder with that date, and
# config.yaml keeps its own as_of. Another DEMO_REQUESTS folder was written for config.yaml's date, so it runs on that.
# Every run writes to a new folder, runs/demo-v2-<date-time>/, and never replaces one. All rule values are
# the placeholders in config.yaml, not Wispr policy. No live CRM, enrichment or email.
set -euo pipefail
cd "$(dirname "$0")"

PQL="${PQL:-uv run pql-scorer}"
PY="${PY:-uv run python}"
PAUSE="${DEMO_PAUSE:-0}"
SHORT="${DEMO_SHORT:-0}"
WIDTH=120  # no printed line is wider than this; a narrower terminal gets its own width, down to 80
RUNS="${DEMO_RUNS:-runs}"
RUN="$RUNS/demo-v2-$(date +%Y%m%d-%H%M%S)"
REQUESTS_DIR="${DEMO_REQUESTS:-demo/v2_requests_11}"
REQUESTS="$REQUESTS_DIR/requests.csv"
ENRICHMENT="$REQUESTS_DIR/enrichment.csv"  # synthetic lookup (display only)
EXAMPLES="Elm Partners,Harborline Freight"  # the worked messages: T01 and T10
SIGNAL_EXAMPLE="Pine Systems"  # step 3's example alert: an admin's click today, and two workspaces
CONFIG="$RUN/config.yaml"  # the copy with the demo's date
AS_OF="$(sed -nE 's/^  as_of: ([0-9-]+).*/\1/p' config.yaml)"  # config.yaml's date, for the older request folders
if [[ "$(basename "$REQUESTS_DIR")" == v2_requests_11 ]]; then AS_OF=2026-12-31; fi

# Color is decided once, here, from this script's own output: the commands below often print into a pipe.
case "${DEMO_COLOR:-}" in
  0 | 1) ;;
  "") if [[ -t 1 && -z "${NO_COLOR:-}" && "${TERM:-dumb}" != dumb ]]; then DEMO_COLOR=1; else DEMO_COLOR=0; fi ;;
  *) echo "error: DEMO_COLOR must be 1 or 0, not '$DEMO_COLOR'; nothing written." >&2; exit 2 ;;
esac
export DEMO_COLOR  # show.py follows it

# Wait for Enter only when a person is there: a terminal on both ends, not CI, and no timed DEMO_PAUSE asked for.
INTERACTIVE=0
if [[ -t 0 && -t 1 && -z "${CI:-}" && -z "${DEMO_PAUSE+set}" ]]; then INTERACTIVE=1; fi
if [[ -t 1 ]]; then
  exec 4>&1  # ask the terminal itself: inside $( ) the output is a pipe
  size="$(stty size <&4 2>/dev/null || echo "0 0")"  # "rows columns"; 0 when it doesn't know
  exec 4>&-
  columns="${size##* }"
  if ((columns > 0 && columns < WIDTH)); then WIDTH=$((columns < 80 ? 80 : columns)); fi
fi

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
show() { $PY -m pql_scorer.v2.show --max-width "$WIDTH" "$@"; }
wrap() {  # break long lines at spaces; the rest of a line keeps its indent (two more after "PASS 1." and "  - ")
  awk -v w="$WIDTH" '{
    if (length($0) <= w) { print; next }
    match($0, /^ */); indent = substr($0, 1, RLENGTH); rest = substr($0, RLENGTH + 1)
    line = indent; hang = indent ((rest ~ /^(PASS|FAIL) |^- /) ? "  " : "")
    n = split(rest, word, / +/); used = 0
    for (i = 1; i <= n; i++) {
      if (used && length(line) + 1 + length(word[i]) > w) { print line; line = hang; used = 0 }
      line = line (used ? " " : "") word[i]; used = 1
      while (length(line) > w) { print substr(line, 1, w); line = hang substr(line, w + 1) }
    }
    print line
  }'
}
say() { echo "$@" | wrap; }
# Colors go on last, after any wrapping, so the codes never count towards a line's width. The codes are the ones
# in src/pql_scorer/v2/color.py, plus bold blue for step headings and bold red for FAIL.
ESC=$'\033'
paint() {  # paint <code>: color every line of the input
  if [[ "$DEMO_COLOR" == 1 ]]; then sed -E "s/^( *)(.*[^ ])/\\1${ESC}[$1m\\2${ESC}[0m/"; else cat; fi
}
GREEN="38;5;34" AMBER="38;5;172" MAGENTA="38;5;206"
say_in() { local code="$1"; shift; say "$@" | paint "$code"; }
closed_won() { sed -e "s/an Enterprise customer/an account with a Closed Won deal/g"; }  # on screen only: any segment
paint_checks() {  # PASS green, FAIL red; the closing count too
  if [[ "$DEMO_COLOR" == 1 ]]; then
    sed -E -e "s/^(PASS|All [0-9]+ checks passed\.)/${ESC}[${GREEN}m\\1${ESC}[0m/" \
      -e "s/^(FAIL|[0-9]+ check\(s\) failed.*|Checks not run.*)/${ESC}[1;38;5;203m\\1${ESC}[0m/"
  else
    cat
  fi
}
enter() {  # wait for Enter; with no more input (Ctrl-D), show the rest without stopping
  printf '\n  [Enter: %s] ' "$1"
  if ! read -r _; then INTERACTIVE=0; echo; fi
}
page() { if [[ "$INTERACTIVE" == 1 ]]; then enter "$1"; fi; echo; }  # between the parts of a step
pause() { if [[ "$INTERACTIVE" == 0 ]] && short; then sleep "$PAUSE"; fi; page "$1"; }  # short mode: a timed pause too
step() {
  if [[ "$INTERACTIVE" == 1 ]]; then enter "step ${1%%.*}"; else sleep "$PAUSE"; fi
  echo
  say_in "1;38;5;75" "== $1"
  echo
}
quiet() { "$@" >> "$RUN/commands.log"; }  # each command's own summary goes to the log

say "Product signals v2 demo: synthetic data as of $AS_OF, local files only, nothing is sent. Run folder: $RUN"
if ((WIDTH < 120)); then say "This terminal is $WIDTH columns wide; the tables read best at 120 or more (widen it and start again)."; fi

step "1. Synthetic data: accounts, the AEs who cover each segment, and the segments (placeholders)"
show set-as-of --config config.yaml --out "$CONFIG" "$AS_OF"
quiet $PQL generate-v2-data --demo --config "$CONFIG" --out "$RUN/data"
show overview --data "$RUN/data" --config "$CONFIG"
say "  The accounts, and how many are in each segment, are made-up fixtures, not market data."
quiet $PQL evaluate-v2 --data "$RUN/data" --config "$CONFIG" --requests "$REQUESTS" --out "$RUN/evaluate"  # shown in step 3

step "2. Clear inbound signals: stated needs on Talk to Sales"
quiet $PQL route-inbound-v2 --data "$RUN/data" --requests "$REQUESTS" --enrichment "$ENRICHMENT" --as-of "$AS_OF" \
  --config "$CONFIG" --out "$RUN/inbound"
if head -n 1 "$REQUESTS" | grep -q request_type; then PART=pages; else PART=form; fi  # two file shapes
say "  Examples of accounts that came in through Talk to Sales, all made up: $REQUESTS"
say "  The form and its workflow are in the deck, not built here. The stated need is already matched to a placeholder list."
say "  Lookups: synthetic, from a local file. No real lookup runs."
echo
say "  Where every request went:"
show outcomes --inbound "$RUN/inbound"
pause "small orgs"
say "  Small orgs: SMB under 100 employees (a placeholder) never reach a rep, to protect AE time. The sales agent is automated and proposed, not built:"
show small-orgs --inbound "$RUN/inbound"
pause "what came with each request"
say "  What came with each request:"
show context --inbound "$RUN/inbound" --part "$PART"
pause "what was looked up"
say "  Looked up (synthetic, no real lookups; links are in the mock messages and request_context.csv):"
show context --inbound "$RUN/inbound" --part lookup
pause "worked messages"
say "  Mock messages (email + Slack, not sent), two examples: a known contact (closed lost before) and a new company:"
if short; then
  echo
  show messages --inbound "$RUN/inbound" --accounts "$EXAMPLES"
else
  IFS=, read -r -a names <<< "$EXAMPLES"
  for i in "${!names[@]}"; do
    if ((i)); then page "next message, ${names[$i]}"; else echo; fi
    show messages --inbound "$RUN/inbound" --accounts "${names[$i]}" --full
  done
fi
echo
say "  The full message for every request sent to an AE or a CSM, with the form answers, is in mock_messages.csv."
pause "requests that went elsewhere"
say "  Sent to the CSM (a customer's request that isn't an expansion; the CSM gets an alert):"
show to-csm --inbound "$RUN/inbound"
say "  The messages and saved files call any account with a Closed Won deal an \"Enterprise customer\", whatever its segment."
echo
say "  Sent to Support (not Sales):"
show table "$RUN/inbound/support.csv" --request-types "$RUN/inbound" \
  --cols request_id,request_type,requester_name,email,other_text \
  --labels Request,"Request type",Requester,Email,"Other (text)"
echo
say_in "$MAGENTA" "  Sent to RevOps for review:"
show table "$RUN/inbound/inbound_review.csv" --request-types "$RUN/inbound" \
  --cols request_id,request_type,email,reason_code,detail --labels Request,"Request type",From,Why,Detail \
  --color Why=revops

step "3. High-intent signals: existing workspaces and users (placeholders)"
say "  One alert per account, to its AE, naming every signal found. The rules, set per segment in config.yaml:"
echo
show signal-rules --config "$CONFIG"
echo
say "  Synthetic clicks: that Wispr logs admin clicks this way is an assumption."
say "  Only admin_clicks looks at requests: it needs no Talk to Sales request from the account since the click. There are dates but no times, so a request on the same day counts as since."
say "  The other signals are independent of requests."
say "  These signals are alerts only: no opportunity is created unless the rep accepts. Creating opportunities is in the deck, not built here; only a verified inbound request would create one directly."
say "  champion_move assumes Wispr can link a person's old and new work email. usage_dip compares one week with the week before, so a holiday can look like a dip."
page "the alerts"
say_in "$GREEN" "  Alerts for AEs (mock: written to a local file, not sent):"
show signals --evaluate "$RUN/evaluate" --config "$CONFIG"
echo
say "  A live version would alert on the day of the signal. This run shows signals from the last 14 days."
page "one alert in full, $SIGNAL_EXAMPLE"
say "  One of them, as its AE would read it (the next step is a suggestion, not a rule):"
echo
show signal-example --evaluate "$RUN/evaluate" --account "$SIGNAL_EXAMPLE"
page "the held alerts"
say_in "$AMBER" "  Held, not sent (an open opportunity, an account with a Closed Won deal, or closed lost recently: the pause, 30 days in every segment for now, a placeholder):"
show held --evaluate "$RUN/evaluate"
echo
say "  Bayberry's account owner set a 90-day pause and a manager approved it (mock data). Without approval, the segment's 30 days applies."
echo
say "  Closed Won deal: any account with one in its history, in any segment. A paid self-serve plan alone doesn't hold an alert."
echo
say "  Limit: no history is kept between runs, so the same click alerts again in every later run until it is outside the window or someone from the account asks for Sales, and the same workspaces for as long as they stay active."

step "4. High-fit signals: new users and workspaces today"
quiet $PQL high-fit-alerts-v2 --data "$RUN/data" --config "$CONFIG" --inbound "$RUN/inbound" --requests "$REQUESTS" \
  --out "$RUN/high_fit"
say "  A real-time alert to the account's AE when a new user or workspace signs up at a high-fit account, or a high-fit contact signs up at any account but a small org. There is no list to work through. It is an alert only: no opportunity is created unless the rep accepts (not built)."
say "  This run plays one day, $AS_OF, as today: earlier sign-ups would have alerted on their own day. The data has dates, no times, and a person starts the run; a live version would run on each sign-up."
echo
say "  High-fit account: the top 20% of each segment's own accounts by employee count (a placeholder), rounded up. Industry is in the proposal, but not in this data."
show sizes --config "$CONFIG" --data "$RUN/data"
echo
say "  High-fit contact: a title with chief, VP, vice president, SVP, EVP, CEO, CFO, CIO, CISO, COO, CRO, CTO, head, director, IT, procurement or security (a placeholder)."
page "today's alerts"
say_in "$GREEN" "  Today's alerts (mock: written to a local file, not sent):"
echo
show high-fit --high-fit "$RUN/high_fit"
page "a sign-up that stays quiet"
say_in "$AMBER" "  Signed up today, but no alert:"
show no-high-fit --high-fit "$RUN/high_fit"
echo
say "  Also never alerted: a small org (SMB under 100 employees), no single clear AE, a duplicate identity, an invalid count, an open opportunity, an account with a Closed Won deal, closed lost recently, or another alert in this run."

# Re-segmentation: an internal check, shown only with DEMO_INTERNAL=1; its quality checks always run.
mkdir "$RUN/reseg"
show set-bands --config "$CONFIG" --out "$RUN/reseg/config.yaml" SMB=1-249 MM=250-2499
quiet $PQL evaluate-v2 --data "$RUN/data" --requests "$REQUESTS" --config "$RUN/reseg/config.yaml" --out "$RUN/reseg/evaluate"
if [[ "${DEMO_INTERNAL:-0}" == 1 ]]; then
  step "Internal: re-segmentation, SMB up to 249 and MM from 250, on the same data (config copy in the run folder)"
  show signals --evaluate "$RUN/reseg/evaluate" --config "$RUN/reseg/config.yaml"
  echo
  say_in "$MAGENTA" "  For RevOps (the AE covers another segment; nothing is reassigned):"
  show table "$RUN/reseg/evaluate/review_queue.csv" --where reason_code=owner_segment_mismatch \
    --cols subject,reason_code,detail --labels Account,Why,Detail --color Why=revops
fi

step "5. Quality checks on the outputs"
$PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$CONFIG" --evaluate "$RUN/evaluate" \
  --requests "$REQUESTS" --inbound "$RUN/inbound" --high-fit "$RUN/high_fit" --as-of "$AS_OF" --require-needs \
  | tee "$RUN/checks.txt" | closed_won | wrap | paint_checks  # the saved file stays plain
echo "Re-segmented config:" >> "$RUN/checks.txt"
if [[ "${DEMO_INTERNAL:-0}" == 1 ]]; then
  echo
  echo "  Re-segmented config:"
  $PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" --requests "$REQUESTS" \
    --evaluate "$RUN/reseg/evaluate" | tee -a "$RUN/checks.txt" | closed_won | wrap | paint_checks
else
  $PY -m pql_scorer.v2.checks --data "$RUN/data" --config "$RUN/reseg/config.yaml" --requests "$REQUESTS" \
    --evaluate "$RUN/reseg/evaluate" >> "$RUN/checks.txt"
fi
echo
say "Done. Everything is in $RUN/"
