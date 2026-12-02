import json
from decimal import Decimal
from pathlib import Path

import pytest

from three_way_match import cii
from three_way_match.matcher import LLM, LLMCall, LLMError, match, norm, rule_match
from three_way_match.measure import load_cases, score

ROOT = Path(__file__).resolve().parents[1]


def test_official_test_invoices_parse():
    files = sorted((ROOT / "data" / "xrechnung").glob("*.xml"))
    assert len(files) == 10
    for f in files:
        inv = cii.read(f)
        assert inv.type_code == "380" and inv.lines and inv.ibans
        assert sum((ln.quantity * ln.net_price).quantize(Decimal("0.01")) for ln in inv.lines) == inv.net_total


def test_generated_invoices_are_consistent():
    cases = load_cases()
    assert len(cases) == 95
    for c in cases:
        inv = cii.read(ROOT / "eval" / c["file"])
        assert inv.po_ref == c["po"]
        assert sorted(ln.line_id for ln in inv.lines) == sorted(c["lines"])
        assert sum((ln.quantity * ln.net_price).quantize(Decimal("0.01")) for ln in inv.lines) == inv.net_total
        assert inv.grand_total > inv.net_total


def test_not_cii(tmp_path):
    p = tmp_path / "x.xml"
    p.write_text("<Invoice/>")
    with pytest.raises(cii.InvoiceError):
        cii.read(p)


ITEMS = [
    {"itemNo": 10, "description": "Buerodrehstuhl, Bezug blau", "supplierPartNo": "", "unit": "XPP", "netPrice": 218,
     "ordered": 10, "received": 10, "invoiced": 0},
    {"itemNo": 20, "description": "Besucherstuhl", "supplierPartNo": "AL1", "unit": "XPP", "netPrice": 218,
     "ordered": 10, "received": 10, "invoiced": 0},
]


def _inv(*lines):
    return cii.Invoice("R1", "380", "2026-11-01", "EUR", "S", "DE1", "45", [], Decimal(0), Decimal(0),
                       [cii.Line(lid, name, sid, Decimal(1), "XPP", Decimal(218)) for lid, name, sid in lines])


def test_rule_match_by_part_number_and_text():
    found = rule_match(_inv(("1", "Stuhl", "AL1"), ("2", "Buerodrehstuhl - Bezug blau", "")), ITEMS)
    assert found["1"].item_no == 20 and found["1"].source == "part_no"
    assert found["2"].item_no == 10 and found["2"].source == "text"
    assert norm("Bürodrehstuhl") == "burodrehstuhl"


class FakeLLM:
    def __init__(self, output):
        self.output = output

    def ask(self, case, text):
        return LLMCall(self.output)


def test_llm_answers_are_checked():
    inv = _inv(("1", "Drehstuhl", ""), ("2", "Zuschlag", ""), ("3", "Stuhl X", ""))
    fake = FakeLLM({"assignments": [
        {"line_id": "1", "item_no": 10, "confidence": "high", "reason": ""},
        {"line_id": "1", "item_no": 20, "confidence": "high", "reason": "twice"},
        {"line_id": "2", "item_no": 99, "confidence": "high", "reason": "not on order"},
        {"line_id": "3", "item_no": 20, "confidence": "low", "reason": "unsure"},
        {"line_id": "7", "item_no": 10, "confidence": "high", "reason": "not asked"}]})
    m = match("c", inv, ITEMS, fake)
    got = {a.line_id: (a.item_no, a.source) for a in m.assignments}
    assert got == {"1": (10, "llm"), "2": (None, "none"), "3": (None, "none")}
    assert len(m.dropped) == 4


def test_replay_needs_matching_recording(tmp_path):
    llm = LLM("haiku", tmp_path, mode="replay")
    with pytest.raises(LLMError, match="no recording"):
        llm.ask("c1", "prompt")
    (tmp_path / "haiku").mkdir()
    (tmp_path / "haiku" / "c1.json").write_text(json.dumps({"key": "other"}))
    with pytest.raises(LLMError, match="another prompt"):
        llm.ask("c1", "prompt")


def test_score():
    case = {"expected": "parked", "reason": "price", "lines": {"1": 10, "2": None}}
    s = score(case, {"outcome": "posted", "reasons": [], "assignments": {"1": 20, "2": 10}})
    assert s["wrong_post"] and not s["correct"] and s["wrong_assignments"] == ["1", "2"]
    ok_case = {"expected": "posted", "reason": None, "lines": {"1": 10}}
    s = score(ok_case, {"outcome": "posted", "reasons": [], "assignments": {"1": 20}})
    assert s["outcome_correct"] and s["wrong_post"] and not s["correct"]
    assert score(ok_case, {"outcome": "rejected", "reasons": ["duplicate"], "assignments": {}})["lines"] == 0
    s = score(case, {"outcome": "parked", "reasons": ["price"], "assignments": {"1": 10, "2": None}})
    assert s["correct"] and s["lines_right"] == 2
