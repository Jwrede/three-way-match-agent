#!/usr/bin/env bash
# One run through the whole flow with a recorded model answer (no model call, no network):
# start the CAP service, let the agent process three invoices, show the clerk's queue, post one.
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=${PORT:-4004}
log=$(mktemp)
(cd cap && PORT=$PORT exec node node_modules/@sap/cds/bin/serve.js >"$log" 2>&1) &
cap=$!
trap 'kill $cap 2>/dev/null || true' EXIT
for _ in $(seq 1 100); do curl -sf "http://127.0.0.1:$PORT/" >/dev/null && break; sleep 0.3; done
export TWM_ODATA_URL="http://127.0.0.1:$PORT/odata/v4/invoice"

echo '$ three-way-match process --model haiku --mode replay eval/invoices/01.12a-freetext.xml eval/invoices/01.12a-price_large.xml eval/invoices/01.10a-extra_line.xml'
three-way-match process --model haiku --mode replay eval/invoices/01.12a-freetext.xml \
  eval/invoices/01.12a-price_large.xml eval/invoices/01.10a-extra_line.xml | tee /tmp/twm-example.jsonl
echo
echo '$ three-way-match queue'
three-way-match queue
id=$(grep 01.12a-price_large /tmp/twm-example.jsonl | python3 -c 'import json,sys; print(json.load(sys.stdin)["invoice_id"])')
echo
echo "\$ three-way-match decide $id post --note 'price increase confirmed by purchasing'"
three-way-match decide "$id" post --note 'price increase confirmed by purchasing'
