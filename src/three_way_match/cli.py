"""three-way-match: command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .matcher import LLM
from .odata import Client, ODataError, quote
from .pipeline import process


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="three-way-match", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("process", help="check invoices (XRechnung/ZUGFeRD CII XML) against the ERP, park or post them")
    p.add_argument("files", nargs="+")
    p.add_argument("--model", help="model for lines the rules cannot assign (e.g. haiku); default: rules only")
    p.add_argument("--mode", choices=["replay", "record"], default="record")
    p.add_argument("--recordings", default="recordings")
    p.add_argument("--url", help="OData base URL (default $TWM_ODATA_URL or http://localhost:4004/odata/v4/invoice)")

    q = sub.add_parser("queue", help="list parked invoices with their blocks (clerk view)")
    q.add_argument("--url")

    d = sub.add_parser("decide", help="clerk decision on a parked invoice")
    d.add_argument("invoice_id")
    d.add_argument("action", choices=["post", "reject"])
    d.add_argument("--note", default=None)
    d.add_argument("--url")

    m = sub.add_parser("measure", help="run the evaluation cases (starts its own CAP service)")
    m.add_argument("--config", action="append", help="rules, haiku, sonnet, ... (repeatable)")
    m.add_argument("--mode", choices=["replay", "record"], default="replay")
    m.add_argument("--out", default="results")
    m.add_argument("--workers", type=int, default=6)
    m.add_argument("--prune", action="store_true", help="delete recordings no case used")

    r = sub.add_parser("report", help="markdown tables from results/summary.json")
    r.add_argument("--results", default="results")

    a = ap.parse_args(argv)
    if a.cmd == "process":
        agent = Client("agent", base_url=a.url)
        llm = LLM(a.model, a.recordings, mode=a.mode) if a.model else None
        for f in a.files:
            out = process(Path(f).stem, f, agent, llm)
            print(json.dumps({k: v for k, v in out.to_json().items() if v not in ([], {}, "", 0, 0.0)}, ensure_ascii=False))
        return 0
    if a.cmd == "queue":
        clerk = Client("clerk", base_url=a.url)
        for inv in clerk.query("SupplierInvoices", filter="status eq 'parked'", orderby="invoiceNumber"):
            blocks = json.loads(inv.get("blocks") or "[]")
            print(f"{inv['ID']}  {inv['supplier_ID']}  {inv['invoiceNumber']}  PO {inv['po_ID']}  {inv['grossAmount']} EUR")
            for b in blocks:
                print(f"    {b['line'] or '-'}: {b['kind']}: {b['detail']}")
            if inv.get("agentNote"):
                print(f"    agent: {inv['agentNote']}")
        return 0
    if a.cmd == "decide":
        clerk = Client("clerk", base_url=a.url)
        body = {"note": a.note} if a.action == "post" else {"reason": a.note}
        try:
            res = clerk.post(f"/SupplierInvoices({quote(a.invoice_id)})/InvoiceService.{a.action}", body)
        except ODataError as e:
            print(f"error: {e.message}", file=sys.stderr)
            return 1
        print(f"{res['ID']} {res['status']} by {res['postedBy']}")
        return 0
    if a.cmd == "measure":
        from .measure import measure
        sums = measure(a.config or ["rules"], a.mode, Path(a.out), workers=a.workers, prune=a.prune)
        for s in sums:
            print(f"{s['config']:8s} correct {s['correct']}/{s['cases']}  wrong posts {s['wrong_posts']}  "
                  f"needless reviews {s['needless_reviews']}  lines {s['lines_right']}/{s['lines']}  "
                  f"cost {s['llm_cost_usd']} USD")
        return 0
    if a.cmd == "report":
        from .report import report
        print(report(Path(a.results)), end="")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
