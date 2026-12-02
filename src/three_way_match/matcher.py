"""Assign invoice lines to purchase order items.

Step 1 (rules): supplier article number equal to the order item's supplier part number, or the
same text after normalisation, with exactly one candidate.
Step 2 (LLM, optional): the remaining lines go to a model through `claude -p` with no tools and a
JSON schema. The model only proposes assignments; the agent drops anything that does not refer to
a line it asked about or to an item of this order, and every low-confidence answer. Quantity,
price, unit and bank checks are not done here: the ERP does them when the invoice is created.

Recordings: every model answer is stored under recordings/<model>/<case>.json together with a key
over system prompt, schema, model, effort and prompt. Replay mode (tests, CI) needs no model.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .cii import Invoice

SYSTEM_PROMPT = """You assist accounts payable with invoice verification (three-way match).
You get the lines of one supplier invoice that could not be matched by article number, and the
items of the purchase order the invoice refers to, with ordered, received and already invoiced
quantities. For each invoice line, name the order item it bills, or null if no order item covers it.

Rules:
- Match on what is billed (product, service, period, location, variant). Price and quantity are
  hints only; never assign a line to an item just because the amount fits.
- Several invoice lines may bill the same order item (split deliveries).
- Surcharges, fees or items that are not on the order get null. Do not stretch an item to cover them.
- Variants matter: a different model, colour, layout, edition or location is a different item.
- confidence "high" only if the line clearly describes that item; otherwise "low".
- Answer for every invoice line you were given, using its line_id exactly."""

SCHEMA = {
    "type": "object",
    "properties": {
        "assignments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line_id": {"type": "string"},
                    "item_no": {"type": ["integer", "null"]},
                    "confidence": {"type": "string", "enum": ["high", "low"]},
                    "reason": {"type": "string"},
                },
                "required": ["line_id", "item_no", "confidence", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["assignments"],
    "additionalProperties": False,
}


class LLMError(Exception):
    pass


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


@dataclass
class Assignment:
    line_id: str
    item_no: int | None
    source: str              # "part_no" | "text" | "llm" | "none"
    confidence: str = ""
    reason: str = ""


@dataclass
class LLMCall:
    output: dict | None
    cost_usd: float = 0.0
    duration_ms: int = 0
    error: str = ""
    replayed: bool = False


@dataclass
class MatchResult:
    assignments: list[Assignment]
    llm: LLMCall | None = None
    dropped: list[str] = field(default_factory=list)   # model answers the agent refused


def rule_match(inv: Invoice, items: list[dict]) -> dict[str, Assignment]:
    out: dict[str, Assignment] = {}
    for ln in inv.lines:
        if ln.seller_id:
            c = [it for it in items if it["supplierPartNo"] and it["supplierPartNo"] == ln.seller_id]
            if len(c) == 1:
                out[ln.line_id] = Assignment(ln.line_id, c[0]["itemNo"], "part_no")
                continue
        c = [it for it in items if norm(it["description"]) == norm(ln.name)]
        if len(c) == 1:
            out[ln.line_id] = Assignment(ln.line_id, c[0]["itemNo"], "text")
    return out


def prompt(inv: Invoice, items: list[dict], open_lines: list, matched: dict[str, Assignment]) -> str:
    lines = [{"line_id": ln.line_id, "description": ln.name, "seller_item_id": ln.seller_id or None,
              "quantity": str(ln.quantity), "unit": ln.unit, "net_price": str(ln.net_price)} for ln in open_lines]
    taken = {a.item_no: a.line_id for a in matched.values()}
    po = [{"item_no": it["itemNo"], "description": it["description"], "unit": it["unit"],
           "net_price": str(it["netPrice"]), "ordered": str(it["ordered"]), "received": str(it["received"]),
           "invoiced_before": str(it["invoiced"]),
           **({"matched_by_article_number_to_line": taken[it["itemNo"]]} if it["itemNo"] in taken else {})}
          for it in items]
    return (f"Supplier: {inv.seller_name}\nInvoice {inv.number}, purchase order {inv.po_ref}\n\n"
            f"<invoice_lines>\n{json.dumps(lines, ensure_ascii=False, indent=1)}\n</invoice_lines>\n\n"
            f"<order_items>\n{json.dumps(po, ensure_ascii=False, indent=1)}\n</order_items>")


def recording_key(model: str, effort: str | None, text: str) -> str:
    h = hashlib.sha256()
    for part in (SYSTEM_PROMPT, json.dumps(SCHEMA, sort_keys=True), model, str(effort), text):
        h.update(part.encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


class LLM:
    """mode "replay": recordings only. mode "record": call claude -p when no matching recording exists."""

    def __init__(self, model: str, recordings: str | Path, mode: str = "replay", effort: str | None = None,
                 timeout: int = 180):
        self.model, self.mode, self.effort, self.timeout = model, mode, effort, timeout
        self.dir = Path(recordings) / model
        self.used: set[Path] = set()

    def ask(self, case: str, text: str) -> LLMCall:
        path = self.dir / f"{case}.json"
        self.used.add(path)
        key = recording_key(self.model, self.effort, text)
        if path.exists():
            rec = json.loads(path.read_text())
            if rec.get("key") == key:
                return LLMCall(rec["output"], rec["cost_usd"] or 0.0, rec["duration_ms"] or 0, rec.get("error", ""), True)
            if self.mode == "replay":
                raise LLMError(f"recording {path} is for another prompt/model (key {rec.get('key')} != {key})")
        elif self.mode == "replay":
            raise LLMError(f"no recording {path}; run with --mode record")
        rec = self._call(text)
        rec["key"] = key
        rec["case"] = case
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
        return LLMCall(rec["output"], rec["cost_usd"] or 0.0, rec["duration_ms"] or 0, rec.get("error", ""))

    def _call(self, text: str) -> dict:
        cmd = ["claude", "-p", "--model", self.model, "--tools", "", "--strict-mcp-config", "--setting-sources", "",
               "--no-session-persistence", "--system-prompt", SYSTEM_PROMPT, "--output-format", "json",
               "--json-schema", json.dumps(SCHEMA), "--max-budget-usd", "0.50"]
        if self.effort:
            cmd += ["--effort", self.effort]
        t0 = time.monotonic()
        rec = {"model": self.model, "effort": self.effort, "prompt": text, "output": None, "cost_usd": None,
               "duration_ms": None}
        with tempfile.TemporaryDirectory(prefix="twm-") as tmp:
            try:
                p = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=self.timeout, cwd=tmp)
            except subprocess.TimeoutExpired:
                rec.update(error=f"timeout after {self.timeout}s", duration_ms=int((time.monotonic() - t0) * 1000))
                return rec
        try:
            out = json.loads(p.stdout)
        except json.JSONDecodeError:
            rec.update(error=(p.stderr or p.stdout)[:300], duration_ms=int((time.monotonic() - t0) * 1000))
            return rec
        rec.update(cost_usd=out.get("total_cost_usd"), duration_ms=out.get("duration_ms"),
                   resolved_models=sorted((out.get("modelUsage") or {}).keys()))
        if out.get("is_error") or out.get("structured_output") is None:
            rec["error"] = str(out.get("result") or out.get("subtype"))[:300]
        else:
            rec["output"] = out["structured_output"]
        return rec


def match(case: str, inv: Invoice, items: list[dict], llm: LLM | None, accept_low: bool = False) -> MatchResult:
    """accept_low=True takes low-confidence answers too (ablation: what the confidence filter prevents)."""
    found = rule_match(inv, items)
    open_lines = [ln for ln in inv.lines if ln.line_id not in found]
    call = None
    dropped: list[str] = []
    if open_lines and llm is not None:
        call = llm.ask(case, prompt(inv, items, open_lines, found))
        asked = {ln.line_id for ln in open_lines}
        valid_items = {it["itemNo"] for it in items}
        seen: set[str] = set()
        for a in (call.output or {}).get("assignments", []):
            lid, no = a.get("line_id"), a.get("item_no")
            if lid not in asked or lid in seen:
                dropped.append(f"{lid}: not asked or answered twice")
                continue
            seen.add(lid)
            if no is None:
                found[lid] = Assignment(lid, None, "llm", a.get("confidence", ""), a.get("reason", ""))
            elif no not in valid_items:
                dropped.append(f"{lid}: item {no} is not on the order")
            elif a.get("confidence") != "high" and not accept_low:
                dropped.append(f"{lid}: item {no} with low confidence")
            else:
                found[lid] = Assignment(lid, no, "llm", a.get("confidence", ""), a.get("reason", ""))
    result = [found.get(ln.line_id) or Assignment(ln.line_id, None, "none") for ln in inv.lines]
    return MatchResult(result, call, dropped)
