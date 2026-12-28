#!/usr/bin/env bash
# Full loop: harvest -> contacts -> vision -> stage -> review -> next.
#   ./run.sh                    use the defaults
#   REGION=6011 STAGE=8 ./run.sh
# Leads waiting for a contact are listed at the end. Add contacts, then run
#   HARVEST=0 ./run.sh          to stage them without searching again.
set -euo pipefail
cd "$(dirname "$0")"
PY=.venv/bin/python
[ -x "$PY" ] || { echo "missing .venv; create it with: python3.11 -m venv .venv && .venv/bin/pip install requests pillow"; exit 1; }

# vision and stage share one budget through this id
export OR_RUN_ID="${OR_RUN_ID:-$(date +%Y%m%d-%H%M%S)}"

if [ "${HARVEST:-1}" = 1 ]; then
  "$PY" harvest.py --region-id "${REGION:-6011}" --limit "${LEADS:-60}" \
    || echo "harvest failed; continuing with stored leads"
fi
"$PY" contacts.py || echo "contact lookup failed; continuing"
"$PY" vision.py --limit "${LEADS:-60}"
"$PY" stage.py --limit "${STAGE:-12}"
if [ -t 0 ]; then "$PY" review.py; else echo "no terminal: run review.py to approve renders"; fi
"$PY" outreach.py next
"$PY" outreach.py lookup
