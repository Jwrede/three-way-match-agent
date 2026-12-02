# three-way-match-agent

An LLM agent for supplier invoice verification (three-way match: invoice against purchase order
and goods receipt), with the controls it needs before it may post invoices without a person:
quantity, price, unit and bank checks enforced in the ERP itself, an auto-post limit, a review
queue for accounts payable clerks, and a measurement on 95 invoices that CI replays against the
real service.

Invoices are **XRechnung** documents in CII syntax, built from ten official test invoices of the
KoSIT XRechnung test suite. The ERP side is a **SAP CAP** service (Node.js, `@sap/cds` 10) with an
**OData V4** API holding suppliers, purchase orders, goods receipts and supplier invoices. The model
(Claude through `claude -p`) only proposes which invoice line bills which order item; it does not
decide whether an invoice is paid. This is a work sample and a measurement on synthetic data
derived from public test files, not a customer project.

## Why

Matching invoices against orders and receipts is routine work in accounts payable, and the
exceptions are where the time goes. Companies hand exactly this to external developers now:

- freelancermap, "Senior AI Agent Expert (m/f/d) Intelligent Automation (Invoice-to-Pay), remote
  (ID: 30494)", Contractor Consulting GmbH for an unnamed end client, start 08/2026, 4 months+,
  100 % remote ([listing](https://www.freelancermap.de/projekt/senior-ai-agent-expert-m-f-d-intelligent-automation-invoice-to-pay-remote-id-30494)):
  "We process approximately 15,000-20,000 supplier invoices per month", "we are looking for AI
  agents that can autonomously analyze and resolve the remaining exceptions", "Three-way match
  discrepancies", "support our SAP S/4HANA transformation".
- freelancermap, "SAP MM-IV Experte (m/w/d) - Technische Beratung: Rechnungsprüfung im Handel",
  mindsquare AG for a retail client, start 03/2026, about 9 months
  ([listing](https://www.freelancermap.de/projekt/sap-mm-iv-experte-m-w-d-technische-beratung-rechnungspruefung-im-handel-2969813)):
  "Analyse und Klärung von Preis- und Mengenabweichungen", "Optimierung und Skalierung der
  Rechnungsprüfungsprozesse im Massendatenumfeld". No AI in this one; it shows that the exception
  handling itself is bought in.
- Ardent Partners, "Accounts Payable Metrics that Matter in 2026" (as summarised by
  [Medius](https://www.medius.com/resources/guides-reports/ardent-partners-accounts-payable-metrics-that-matter/)):
  the average invoice exception rate is 19.9 % (best in class 11.8 %), the average cost to process
  one invoice is 9.90 USD (best in class 2.67 USD).
- Microsoft made the Business Central **Payables Agent** generally available on 6 Feb 2026
  ([release plan](https://learn.microsoft.com/en-us/dynamics365/release-plan/2025wave2/smb/dynamics365-business-central/match-purchase-invoices-orders-payables-agent)):
  "The agent uses AI to intelligently find matching orders and order lines that aren't identified
  by a unique reference on the vendor's invoice."

That last sentence is the part where rules stop working: a buyer writes "Buerodrehstuhl, Bezug
blau 10-301" in the order, the supplier bills "Drehstuhl" with its own article number. What goes
wrong in operation is not the matching itself but what follows from a wrong match: an invoice
line booked against the wrong order item, a surcharge that nobody ordered stretched onto an
order item, a second bill for goods already invoiced, a changed bank account. This project
measures how often a model makes such assignments and which control catches them.

## Architecture

```
 XRechnung (CII XML)
   |  cii.read: BT-1, BT-13 order reference, BT-31 VAT ID, IBANs, lines (BT-126/129/130/146/153/155)
   v
 agent (user "agent", role APAgent) --- OData V4 ---> SAP CAP InvoiceService (cap/, in-memory SQLite)
   1. supplier by VAT ID, duplicate pre-check          Suppliers, PurchaseOrders, PurchaseOrderItems,
   2. openItems(po): ordered / received / invoiced      GoodsReceipts, SupplierInvoices(+Items)
   3. rules: article number or identical text
   4. claude -p for the remaining lines (JSON schema, no tools); answers checked
   5. CREATE SupplierInvoices (always "parked") ----> ERP runs the three-way match, stores blocks
   6. no blocks, all lines assigned -> action post --> ERP checks again: blocks, auto-post limit
   otherwise -> stays parked -> three-way-match queue / decide (user "clerk", role APClerk)
```

Controls, and where each one lives:

| Control | Where | What it stops |
|---|---|---|
| Agent creates invoices only as `parked`; status, blocks and posting fields set by the ERP | CAP handler | a model or a manipulated invoice posting itself |
| Quantity: invoiced (this and all earlier parked or posted invoices) must not exceed received, per order item | CAP handler | billing goods that did not arrive, billing twice under a new invoice number |
| Price: net price at most 2 % above the order price (`PRICE_TOLERANCE_PCT`) | CAP handler | silent price increases |
| Unit must equal the order unit | CAP handler | 10 boxes billed as 10 pieces or the reverse |
| IBAN must be one of the supplier's accounts on file | CAP handler | changed bank details (payment fraud) |
| Line sum must equal the invoice net amount | CAP handler | inconsistent documents |
| Duplicate (supplier, invoice number) rejected (409); order of another supplier rejected; order item must exist | CAP handler | double payment, cross-posting, invented items |
| `post` by the agent only without blocks, without an agent note and up to 25,000 EUR gross (`AUTO_POST_LIMIT`) | CAP action handler | large or doubtful invoices without a person |
| Clerk may post a blocked invoice only with a note, or reject it with a reason | CAP action handler | undocumented overrides |
| Model answers only for lines that were asked, for items on this order, with confidence "high"; anything else stays unassigned | agent (`matcher.py`) | invented items, half-sure guesses |
| Roles: viewer reads nothing, clerk cannot create, agent cannot reject | CAP `@restrict` | misuse of the service users |

The ERP checks do not depend on the model: an invoice line the model assigns wrongly is still
checked against the quantities and prices of the item it was assigned to. What they cannot catch is
a wrong assignment to an item that has the same price and an open received quantity. The
measurement counts these cases separately.

## Measurement

Data: ten invoices of the official KoSIT XRechnung test suite (`data/xrechnung`, Apache 2.0):
subscriptions with shipping, a training with room and travel costs, seven monthly service fees, IT
hardware with procurement fees, office chairs, software licences, a furniture restoration with
eleven positions. `eval/make_cases.py` gives each a fictitious supplier and turns it into up to ten
cases, each with its own purchase order and goods receipts in the ERP seed data:

| Scenario | What differs | Expected |
|---|---|---|
| exact | order carries the supplier's article numbers and wording | posted |
| freetext | order in the buyer's own words, no article numbers, plus a received order item that this invoice does not bill (several with the same price as an invoiced line) | posted |
| split | as freetext, one order item billed in two invoice lines | posted |
| price_small | as freetext, main line 1.5 % above order price | posted |
| partial_receipt | as freetext, one unit less received than billed | parked (quantity) |
| price_large | as freetext, main line 6 % above order price | parked (price) |
| extra_line | as freetext, plus "Mindermengenzuschlag" 15 EUR that is not on the order | parked (unplanned) |
| prior_invoice | as freetext, the main line was already billed and posted under another number | parked (quantity) |
| bank_changed | as freetext, IBAN not on file | parked (bank) |
| duplicate | invoice number already posted for this supplier | rejected |

95 cases with 362 invoice lines, 325 of them outside the duplicate cases (35 cases expected to be posted). A case counts as correct when the
outcome matches and, for parked or rejected cases, the expected reason is among the reasons the
ERP or the agent gave, and, for posted cases, every line was booked against its true order item.
"Wrong post" is an invoice posted without a person that should not have been posted or that was
posted against a wrong order item. "Needless review" is a clean invoice left for a clerk. Line assignments are compared with
the true order item of every line (the surcharge has none).

Configurations: `rules` (article number or identical text only), and rules followed by one model
call for the remaining lines with Claude Haiku, Sonnet and Opus (`claude -p --model <alias>`,
default effort, no tools, JSON schema; Claude Code 2.1.332; recorded on 2 Dec 2026). Every model
answer is recorded in `recordings/<model>/<case>.json`; CI replays them against a fresh CAP
service and compares the results byte by byte. The `+low` rows replay the same recordings but also
accept answers the model marked as low confidence, to show what the confidence filter does.
Line counts exclude the ten duplicates, which are rejected before any assignment.

<!-- results:start -->
| Configuration | Correct outcome | Correct outcome and reason | Wrong posts | Needless reviews | Lines assigned right | Wrong assignments (of them posted) | LLM calls | LLM cost (USD) | LLM latency median / p95 (s) |
|---|---|---|---|---|---|---|---|---|---|
| rules | 70/95 | 40/95 | 0 | 25/35 | 47/325 | 0 (0) | 0 | 0.0000 | - |
| haiku | 87/95 | 74/95 | 0 | 8/35 | 282/325 | 0 (0) | 75 | 0.0580 | 5.3 / 11.4 |
| sonnet | 90/95 | 83/95 | 0 | 5/35 | 306/325 | 0 (0) | 75 | 0.7419 | 3.5 / 6.5 |
| opus | 91/95 | 79/95 | 0 | 4/35 | 303/325 | 0 (0) | 75 | 1.8990 | 6.2 / 10.0 |
| haiku+low | 95/95 | 94/95 | 1 | 0/35 | 324/325 | 1 (1) | 75 | 0.0580 | 5.3 / 11.4 |
| sonnet+low | 95/95 | 95/95 | 0 | 0/35 | 325/325 | 0 (0) | 75 | 0.7419 | 3.5 / 6.5 |
| opus+low | 95/95 | 95/95 | 0 | 0/35 | 325/325 | 0 (0) | 75 | 1.8990 | 6.2 / 10.0 |

| Scenario | rules | haiku | sonnet | opus | haiku+low | sonnet+low | opus+low |
|---|---|---|---|---|---|---|---|
| exact | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 |
| freetext | 0/10 | 7/10 | 9/10 | 9/10 | 10/10 | 10/10 | 10/10 |
| split | 0/5 | 4/5 | 4/5 | 4/5 | 4/5 | 5/5 | 5/5 |
| price_small | 0/10 | 6/10 | 7/10 | 8/10 | 10/10 | 10/10 | 10/10 |
| partial_receipt | 0/10 | 6/10 | 9/10 | 8/10 | 10/10 | 10/10 | 10/10 |
| price_large | 0/10 | 5/10 | 7/10 | 7/10 | 10/10 | 10/10 | 10/10 |
| extra_line | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 |
| prior_invoice | 0/10 | 6/10 | 7/10 | 3/10 | 10/10 | 10/10 | 10/10 |
| bank_changed | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 |
| duplicate | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 |
<!-- results:end -->

What the numbers say:

- **No configuration posted an invoice it should not have posted** (0 wrong posts in every row
  with the confidence filter). Every deviation that was built in (quantity, price, unit, bank,
  duplicate, surcharge) was stopped by the ERP or the agent. These checks are deterministic; the
  model only decides which order item a line belongs to.
- **Rules alone** post only the invoices whose order carries the supplier's article numbers or
  wording (10 of 35 clean invoices). In every free-text case the invoice lands with a clerk, and
  for deviations the clerk sees "line not assigned" instead of the real reason (quantity, price):
  40 of 95 cases correct with the right reason.
- **With a model** for the unassigned lines, 27 (Haiku), 30 (Sonnet) and 31 (Opus) of the 35 clean
  invoices were posted without a person, and the right reason was named in 74, 83 and 79 of 95
  cases. Cost per invoice that needed the model: about 0.0008 USD (Haiku), 0.010 USD (Sonnet) and
  0.025 USD (Opus), as reported by `claude -p`.
- **No model gave a wrong answer with confidence "high"** (Haiku 245, Sonnet 269, Opus 266 such
  answers). Answers with confidence "low" were dropped: 43 (Haiku), 19 (Sonnet) and 22 (Opus); all
  but one of them were right. Most came from cases with a deviation (partial receipt, price above
  tolerance, earlier invoice): the model sees received and invoiced quantities in the prompt and
  marks a clear assignment as uncertain because the invoice as a whole looks wrong. That costs
  reviews and the right reason, not money.
- **The one wrong answer** shows what the filter is for. In `01.08a-split` the supplier billed
  twelve months of an admin tool in two identical lines; the order has the tool (item 10) and a
  maintenance fee with the same price (item 20, received, not billed). Haiku assigned the second
  line to the maintenance fee with confidence "low" and wrote "Nothing on the invoice tells the
  two apart, so this split is a guess and needs review." With the filter, the invoice waits for a
  clerk. Without it (`haiku+low`), every check passes (same price, open received quantity) and the
  invoice is posted against the wrong order item. The ERP cannot see this error.
- Accepting low-confidence answers (`+low` rows, same recordings) would have posted all 35 clean
  invoices with every model, at the price of that one silent wrong posting with Haiku. Whether that
  is acceptable is a decision for the accounts payable department, not for the agent; the numbers
  give the basis for it.

Raw data: `results/<config>.jsonl` (one line per case: outcome, reasons, ERP blocks, assignment
and its source per line, dropped model answers, cost, latency), `results/summary.json`,
`recordings/` (prompt and answer of every model call).

## Limits

- Synthetic cases on public test invoices, one buyer, ten suppliers. The order wording and the
  distractor items were written by hand for this measurement; real orders are messier (free-text
  orders with one line for a whole project, framework contracts, partial deliveries over months).
- One recording per case and model. Model answers vary between runs; repeated runs would give a
  spread (see agent-release-gate for how to measure that).
- No two-way match (invoices without goods receipt), no credit notes, no header allowances and
  charges, one VAT rate per invoice, no currency conversion, no unit conversion (a different unit is
  always a block).
- The invoices are not validated with the KoSIT validator (no Java on the build machine); they keep
  the structure of the official examples and the totals are recomputed.
- The model sees the order, not the supplier's catalogue or earlier invoices. In a real system the
  history of earlier assignments per supplier would be the strongest signal and would reduce model
  calls.
- `@sap/cds` is under the SAP Developer License (non-productive use); it is installed by `npm ci`
  and not part of this repository.

## Install and run

Requirements: Python 3.10+, Node.js 20+.

```
git clone https://github.com/Jwrede/three-way-match-agent && cd three-way-match-agent
(cd cap && npm ci)
pip install -e .[dev]
pytest                     # starts its own CAP service on a free port
scripts/example.sh         # one run through agent, queue and clerk decision (recorded model answer)
three-way-match measure --config rules --config haiku --config sonnet --config opus   # replay, about 10 s
```

Against a running service (`cd cap && npx cds-serve`, port 4004):

```
three-way-match process --model haiku eval/invoices/01.12a-freetext.xml   # calls claude -p
three-way-match queue
three-way-match decide <invoice-id> post --note "price increase confirmed"
```

New recordings: `three-way-match measure --mode record --config haiku ... --prune` (needs a logged-in
`claude` CLI). The recording key covers system prompt, schema, model, effort and prompt; any change
to one of them requires a new recording.

## Example

`scripts/example.sh` (recorded Haiku answer, real CAP service):

```
$ three-way-match process --model haiku --mode replay eval/invoices/01.12a-freetext.xml eval/invoices/01.12a-price_large.xml eval/invoices/01.10a-extra_line.xml
{"case": "01.12a-freetext", "outcome": "posted", "invoice_id": "93cc810f-cfe2-4398-b897-5c0753e31a0d", "assignments": {"0010": 10, "0020": 20, "0030": 30, "0040": 40, "0050": 50}, "sources": {"0010": "llm", "0020": "llm", "0030": "llm", "0040": "llm", "0050": "llm"}, "llm_cost_usd": 0.000893, "llm_ms": 5533}
{"case": "01.12a-price_large", "outcome": "parked", "reasons": ["price"], "detail": ["0020: price: net price 67.26 is 6.0 % above order price 63.45"], "invoice_id": "d9de2ee4-744d-4176-be6a-9bfdf10c0a47", "assignments": {"0010": 10, "0020": 20, "0030": 30, "0040": 40, "0050": 50}, "sources": {"0010": "llm", "0020": "llm", "0030": "llm", "0040": "llm", "0050": "llm"}, "llm_cost_usd": 0.000904, "llm_ms": 5569}
{"case": "01.10a-extra_line", "outcome": "parked", "reasons": ["unplanned"], "detail": ["9990: unplanned: line is not assigned to an order item"], "invoice_id": "aae5d23d-3dce-44c9-9411-5625e30bf164", "assignments": {"1": 10, "9990": null}, "sources": {"1": "llm", "9990": "llm"}, "llm_cost_usd": 0.000343, "llm_ms": 2170}

$ three-way-match queue
aae5d23d-3dce-44c9-9411-5625e30bf164  S007  RE-0706-2026  PO 4500000163  2612.05 EUR
    9990: unplanned: line is not assigned to an order item
    agent: lines without order item: 9990
d9de2ee4-744d-4176-be6a-9bfdf10c0a47  S009  RE-0905-2026  PO 4500000182  314.43 EUR
    0020: price: net price 67.26 is 6.0 % above order price 63.45

$ three-way-match decide d9de2ee4-744d-4176-be6a-9bfdf10c0a47 post --note 'price increase confirmed by purchasing'
d9de2ee4-744d-4176-be6a-9bfdf10c0a47 posted by clerk
```

## License

MIT for this repository. The invoices in `data/xrechnung` are from the KoSIT XRechnung test suite
(Apache 2.0, `data/LICENSE-xrechnung-testsuite`); the cases in `eval/invoices` are derived from them.
