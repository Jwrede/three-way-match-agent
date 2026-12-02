"""ERP-side rules over OData against the CAP service (needs node and `npm ci` in cap/)."""

import json
from pathlib import Path

import pytest

from three_way_match.odata import Client, ODataError, quote
from three_way_match.pipeline import process

ROOT = Path(__file__).resolve().parents[1]
PO = "4500000102"        # 01.01a freetext: items 10 (288.79), 20 (26.07), 30 (26.07), all received once
IBAN = "DE86370501980000001001"


def body(number, items, iban=IBAN, po=PO, supplier="S001", **kw):
    net = round(sum(i["quantity"] * i["netPrice"] for i in items), 2)
    return {"supplier_ID": supplier, "invoiceNumber": number, "po_ID": po, "netAmount": net,
            "grossAmount": round(net * 1.07, 2), "iban": iban, "items": items, **kw}


def item(no, qty=1, price=26.07, unit="XPP"):
    return {"lineId": str(no), "poItemNo": no, "description": "x", "quantity": qty, "unit": unit, "netPrice": price}


def post(c, inv_id, **body):
    return c.post(f"/SupplierInvoices({quote(inv_id)})/InvoiceService.post", body)


def test_roles(erp_url):
    viewer = Client("viewer", base_url=erp_url)
    with pytest.raises(ODataError) as e:
        viewer.query("PurchaseOrders")
    assert e.value.status == 403
    clerk = Client("clerk", base_url=erp_url)
    with pytest.raises(ODataError) as e:
        clerk.post("/SupplierInvoices", body("T-ROLE", [item(20)]))
    assert e.value.status == 403


def test_status_is_set_by_erp_and_blocks_stop_the_agent(erp_url):
    agent = Client("agent", base_url=erp_url)
    inv = agent.post("/SupplierInvoices", body("T-1", [item(20, price=26.70)], status="posted", blocks="[]"))
    assert inv["status"] == "parked"
    assert [b["kind"] for b in json.loads(inv["blocks"])] == ["price"]   # 2.4 % above order price
    with pytest.raises(ODataError) as e:
        post(agent, inv["ID"])
    assert e.value.status == 403 and "block" in e.value.message
    clerk = Client("clerk", base_url=erp_url)
    with pytest.raises(ODataError, match="needs a note"):
        post(clerk, inv["ID"])
    assert post(clerk, inv["ID"], note="price increase agreed by phone")["status"] == "posted"


def test_price_tolerance_and_quantity_over_several_invoices(erp_url):
    agent = Client("agent", base_url=erp_url)
    a = agent.post("/SupplierInvoices", body("T-2", [item(30, price=26.59)]))   # +1.99 %
    assert json.loads(a["blocks"]) == []
    b = agent.post("/SupplierInvoices", body("T-3", [item(30)]))                  # second bill for item 30
    assert [x["kind"] for x in json.loads(b["blocks"])] == ["quantity"]
    open_ = {o["itemNo"]: o for o in agent.get(f"/openItems(po={quote(PO)})")["value"]}
    assert open_[30]["invoiced"] == 2 and open_[30]["received"] == 1


def test_rejections(erp_url):
    agent = Client("agent", base_url=erp_url)
    with pytest.raises(ODataError) as e:
        agent.post("/SupplierInvoices", body("T-4", [item(20)], supplier="S002"))
    assert e.value.status == 400 and "belongs to supplier" in e.value.message
    with pytest.raises(ODataError, match="has no item 70"):
        agent.post("/SupplierInvoices", body("T-5", [item(70)]))
    agent.post("/SupplierInvoices", body("T-6", [item(10, price=288.79)]))
    with pytest.raises(ODataError) as e:
        agent.post("/SupplierInvoices", body("T-6", [item(10, price=288.79)]))
    assert e.value.status == 409


def test_unit_bank_unplanned_and_limit(erp_url):
    agent = Client("agent", base_url=erp_url)
    po = "4500000111"   # 01.03a exact
    inv = agent.post("/SupplierInvoices", body("T-7", [item(10, price=152.34, unit="C62"),
                                                       {**item(None, price=5), "lineId": "x"}],
                                               iban="DE02100100100000900001", po=po, supplier="S002"))
    assert sorted(b["kind"] for b in json.loads(inv["blocks"])) == ["bank", "unit", "unplanned"]
    big = agent.post("/SupplierInvoices", body("T-8", [item(20, price=17.94)], po=po, supplier="S002",
                                               iban="DE59370501980000001002", grossAmount=30000))
    assert json.loads(big["blocks"]) == []
    with pytest.raises(ODataError, match="auto-post limit"):
        post(agent, big["ID"])
    clerk = Client("clerk", base_url=erp_url)
    r = clerk.post(f"/SupplierInvoices({quote(big['ID'])})/InvoiceService.reject", {"reason": "test"})
    assert r["status"] == "rejected"


def test_pipeline_rules_only(erp_url):
    agent = Client("agent", base_url=erp_url)
    out = process("01.10a-exact", ROOT / "eval" / "invoices" / "01.10a-exact.xml", agent)
    assert out.outcome == "posted" and out.sources == {"1": "part_no"}
    out = process("01.10a-freetext", ROOT / "eval" / "invoices" / "01.10a-freetext.xml", agent)
    assert out.outcome == "parked" and out.reasons == ["unplanned"]
    out = process("01.10a-duplicate", ROOT / "eval" / "invoices" / "01.10a-duplicate.xml", agent)
    assert out.outcome == "rejected" and out.reasons == ["duplicate"]
