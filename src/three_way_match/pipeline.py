"""One invoice through the agent: read, look up supplier and order in the ERP, assign lines, park
the invoice in the ERP (which runs the three-way match checks) and post it only if the ERP found
no block. The agent never decides about quantities, prices or bank details itself."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import cii
from .matcher import LLM, match
from .odata import Client, ODataError, quote


@dataclass
class Outcome:
    case: str
    outcome: str                    # posted | parked | rejected
    reasons: list[str] = field(default_factory=list)    # block kinds, or rejection kind
    detail: list[str] = field(default_factory=list)
    invoice_id: str | None = None
    assignments: dict[str, int | None] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    llm_cost_usd: float = 0.0
    llm_ms: int = 0
    llm_error: str = ""

    def to_json(self) -> dict:
        return asdict(self)


def _reject(case: str, kind: str, msg: str, **kw) -> Outcome:
    return Outcome(case, "rejected", [kind], [msg], **kw)


def process(case: str, path: str | Path, agent: Client, llm: LLM | None = None, accept_low: bool = False) -> Outcome:
    try:
        inv = cii.read(path)
    except cii.InvoiceError as e:
        return _reject(case, "unreadable", str(e))
    if inv.type_code not in ("380", "384"):
        return _reject(case, "type", f"document type {inv.type_code} is not handled automatically")
    sup = agent.query("Suppliers", filter=f"vat eq {quote(inv.seller_vat)}")
    if len(sup) != 1:
        return _reject(case, "supplier", f"no unique supplier with VAT ID {inv.seller_vat!r}")
    sup = sup[0]
    if not inv.po_ref:
        return _reject(case, "no_po", "invoice has no purchase order reference (BT-13)")
    # cheap pre-check so a duplicate costs no model call; the ERP enforces it again on create
    dup = agent.query("SupplierInvoices", filter=f"supplier_ID eq {quote(sup['ID'])} and "
                      f"invoiceNumber eq {quote(inv.number)} and status ne 'rejected'", select="ID,status")
    if dup:
        return _reject(case, "duplicate", f"invoice {inv.number} of {sup['ID']} already exists ({dup[0]['status']})")
    try:
        items = agent.get(f"/openItems(po={quote(inv.po_ref)})").get("value", [])
    except ODataError as e:
        return _reject(case, "po", e.message)
    m = match(case, inv, items, llm, accept_low)
    kw = dict(assignments={a.line_id: a.item_no for a in m.assignments},
              sources={a.line_id: a.source for a in m.assignments}, dropped=m.dropped)
    if m.llm:
        kw.update(llm_cost_usd=round(m.llm.cost_usd, 6), llm_ms=m.llm.duration_ms, llm_error=m.llm.error)
    unassigned = [a.line_id for a in m.assignments if a.item_no is None]
    by_id = {a.line_id: a.item_no for a in m.assignments}
    body = {
        "supplier_ID": sup["ID"], "invoiceNumber": inv.number, "po_ID": inv.po_ref, "invoiceDate": inv.issue_date or None,
        "netAmount": float(inv.net_total), "grossAmount": float(inv.grand_total),
        "iban": inv.ibans[0] if inv.ibans else "",
        "agentNote": f"lines without order item: {', '.join(unassigned)}" if unassigned else None,
        "items": [{"lineId": ln.line_id, "poItemNo": by_id[ln.line_id], "description": ln.name[:200],
                   "quantity": float(ln.quantity), "unit": ln.unit, "netPrice": float(ln.net_price)}
                  for ln in inv.lines],
    }
    try:
        created = agent.post("/SupplierInvoices", body)
    except ODataError as e:
        kind = "duplicate" if e.status == 409 else "erp"
        return _reject(case, kind, e.message, **kw)
    blocks = json.loads(created.get("blocks") or "[]")
    out = Outcome(case, "parked", sorted({b["kind"] for b in blocks}),
                  [f"{b['line'] or '-'}: {b['kind']}: {b['detail']}" for b in blocks], created["ID"], **kw)
    if blocks or unassigned:
        if unassigned and "unplanned" not in out.reasons:
            out.reasons.append("unplanned")
        return out
    try:
        agent.post(f"/SupplierInvoices({quote(created['ID'])})/InvoiceService.post", {"note": None})
        out.outcome = "posted"
    except ODataError as e:
        out.reasons.append("limit" if "limit" in e.message else "erp")
        out.detail.append(e.message)
    return out
