"""Generate the evaluation cases and the ERP seed data from the official XRechnung test invoices.

Input: ten CII invoices from the KoSIT XRechnung test suite (data/xrechnung, Apache 2.0).
Output (all deterministic, CI regenerates and compares byte for byte):
  eval/invoices/<case>.xml     one XRechnung CII invoice per case
  eval/cases.jsonl             expected outcome and expected line assignment per case
  cap/db/data/*.csv            suppliers, purchase orders, goods receipts, earlier invoices

Each base invoice gets a fictitious supplier (name, VAT ID, IBAN) and, per scenario, its own
purchase order. Scenario "exact" writes the supplier's article numbers and the invoice wording
into the order; every other scenario writes the order the way a buyer would: own wording, no
supplier article numbers, plus open items that were received but are not on this invoice.
"""

from __future__ import annotations

import csv
import io
import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "xrechnung"
OUT = ROOT / "eval"
SEED = ROOT / "cap" / "db" / "data"

RSM = "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
RAM = "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
NS = {"rsm": RSM, "ram": RAM}
for p, u in [("rsm", RSM), ("ram", RAM), ("qdt", "urn:un:unece:uncefact:data:standard:QualifiedDataType:100"),
             ("udt", "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100")]:
    ET.register_namespace(p, u)

C = Decimal("0.01")

# Buyer wording of every invoice line (same order as the invoice), and received open items of the
# same order that this invoice does not bill. Distractors marked "same price" cost exactly what one
# invoiced line costs, so a wrong assignment to them passes every quantity and price check.
BASES = {
    "01.01a": dict(supplier="Fachverlag Kappel KG", po=["Abo Fachzeitschrift Verwaltung, Jahresbezug Inland",
                                                       "Versandpauschale Abo"],
                   distract=[("Sonderheft Vergaberecht (Abo-Beilage)", "1", "XPP", "26.07")]),
    "01.03a": dict(supplier="Verlag Hollmann GmbH", po=["DVBl Deutsches Verwaltungsblatt, Hefte 13-24/2016",
                                                       "Porto Zeitschriftenabo"],
                   distract=[("NVwZ Neue Zeitschrift fuer Verwaltungsrecht, Hefte 13-24/2016", "1", "XPP", "152.34")]),
    "01.05a": dict(supplier="Akademie Rennert GmbH", po=["Inhouse-Schulung Projektmanagement (Trainertage)",
                                                        "Seminarraum inkl. Technik, je Tag",
                                                        "Reisekosten Trainer pauschal",
                                                        "Teilnehmerunterlagen gedruckt"],
                   distract=[("Zertifikatspruefung je Teilnehmer", "11", "XPP", "20")]),
    "01.06a": dict(supplier="Netzwerk Service Lindner AG",
                   po=[f"Betriebsservice Rechenzentrum, Leistungsschein {x} (Monat)" for x in "ABCDEFG"],
                   distract=[("Betriebsservice Rechenzentrum, Leistungsschein H (Monat)", "1", "MON", "306.05")]),
    "01.08a": dict(supplier="Systemhaus Brandt GmbH", po=["Lizenz Admin-Werkzeug (zentrale Verwaltung), Monatsmiete"],
                   distract=[("Wartung Admin-Werkzeug, Monatspauschale", "12", "XPP", "197.89")]),
    "01.09a": dict(supplier="Systemhaus Brandt Paketierung GmbH",
                   po=["Softwarepaketierung Kofax Capture 10.2 (180 Arbeitsplaetze)"],
                   distract=[("Softwarepaketierung Adobe Reader (180 Arbeitsplaetze)", "1", "XPP", "1450")]),
    "01.10a": dict(supplier="Bueromoebel Albers GmbH", po=["Buerodrehstuhl, Bezug blau 10-301"],
                   distract=[("Besucherstuhl stapelbar, Bezug blau 10-301", "10", "XPP", "218")]),
    "01.11a": dict(supplier="IT-Handel Conrad Nord GmbH", po=["LTE-Router mobil (Huawei E5573), schwarz",
                                                             "Bearbeitungsgebuehr Beschaffung",
                                                             "Fracht"],
                   distract=[("LTE-Router mobil (Huawei E5576), weiss", "3", "XPP", "71.42")]),
    "01.12a": dict(supplier="IT-Handel Conrad Sued GmbH", po=["Tastatur-Maus-Set kabellos, weiss",
                                                             "Maus Logitech MX Master",
                                                             "Tastatur QWERTZ (deutsches Layout)",
                                                             "Bearbeitungsgebuehr Beschaffung",
                                                             "Fracht"],
                   distract=[("Tastatur QWERTY (US-Layout)", "2", "XPP", "47.82")]),
    "01.13a": dict(supplier="Restaurierungswerkstatt Voigt", po=[
        "Kanten Neorokokosofa aussetzen (Pos. N2)",
        "Kanten Sofa um 1780 aussetzen (Pos. N2)",
        "Pigmentanalyse",
        "Querschliff Probe",
        "Furnier niederlegen, Anteil 50 %",
        "Transport Werkstatt, Anteil 25 %",
        "Sofa um 1780: Oberflaechenreinigung",
        "Sofa um 1780: Bein ergaenzen, konstruktive Sicherung",
        "Sofa um 1780: rotbraune Fassung abnehmen, Anteil 50 %",
        "Neorokokosofa: konstruktive Sicherung",
        "Neorokokosofa: Reinigung und Fassungssicherung, Anteil 50 %"],
                   distract=[("Neorokokosofa: Polsterung erneuern", "1", "XPP", "400")]),
}

# scenario -> expected outcome; the first reason is the one the ERP must report
SCENARIOS = ["exact", "freetext", "split", "partial_receipt", "price_small", "price_large", "extra_line",
             "prior_invoice", "duplicate", "bank_changed"]
EXPECT = {"exact": "posted", "freetext": "posted", "split": "posted", "price_small": "posted",
          "partial_receipt": "parked", "price_large": "parked", "extra_line": "parked", "prior_invoice": "parked",
          "bank_changed": "parked", "duplicate": "rejected"}
REASON = {"partial_receipt": "quantity", "price_large": "price", "extra_line": "unplanned",
          "prior_invoice": "quantity", "bank_changed": "bank", "duplicate": "duplicate"}


def iban(bank: str, account: int) -> str:
    bban = f"{bank}{account:010d}"
    num = int(bban + "131400")  # DE00
    return f"DE{98 - num % 97:02d}{bban}"


def vat(n: int) -> str:
    return f"DE{300000000 + n * 7919:09d}"


def q(x) -> Decimal:
    return Decimal(str(x)).quantize(C, ROUND_HALF_UP)


def fmt(d: Decimal) -> str:
    s = format(d.normalize(), "f")
    return s


def find(el, path):
    return el.find(path, NS)


def make_invoice(base: str, case: str, sup: dict, po_id: str, inv_no: str, lines: list[dict], iban_list: list[str]) -> bytes:
    tree = ET.parse(SRC / f"{base}-INVOICE_uncefact.xml")
    root = tree.getroot()
    find(root, "rsm:ExchangedDocument/ram:ID").text = inv_no
    agr = find(root, ".//ram:ApplicableHeaderTradeAgreement")
    seller = find(agr, "ram:SellerTradeParty")
    find(seller, "ram:Name").text = sup["name"]
    for reg in seller.findall("ram:SpecifiedTaxRegistration", NS):
        idel = find(reg, "ram:ID")
        if idel.get("schemeID") == "VA":
            idel.text = sup["vat"]
    old = find(agr, "ram:BuyerOrderReferencedDocument")
    if old is not None:
        agr.remove(old)
    ref = ET.Element(f"{{{RAM}}}BuyerOrderReferencedDocument")
    ET.SubElement(ref, f"{{{RAM}}}IssuerAssignedID").text = po_id
    kids = list(agr)
    pos = max(i for i, k in enumerate(kids) if k.tag.split("}")[1] in
              ("BuyerTradeParty", "SellerTaxRepresentativeTradeParty", "SellerOrderReferencedDocument")) + 1
    agr.insert(pos, ref)
    for el, val in zip(root.iter(f"{{{RAM}}}IBANID"), iban_list):
        el.text = val

    tx = find(root, "rsm:SupplyChainTradeTransaction")
    orig = tx.findall("ram:IncludedSupplyChainTradeLineItem", NS)
    template = {i: el for i, el in enumerate(orig)}
    for el in orig:
        tx.remove(el)
    total = Decimal(0)
    for n, ln in enumerate(lines):
        el = _copy(template[ln["src"]])
        find(el, "ram:AssociatedDocumentLineDocument/ram:LineID").text = ln["line_id"]
        prod = find(el, "ram:SpecifiedTradeProduct")
        find(prod, "ram:Name").text = ln["name"]
        sid = find(prod, "ram:SellerAssignedID")
        if ln.get("drop_seller_id") and sid is not None:
            prod.remove(sid)
        find(el, ".//ram:NetPriceProductTradePrice/ram:ChargeAmount").text = fmt(ln["price"])
        g = find(el, ".//ram:GrossPriceProductTradePrice/ram:ChargeAmount")
        if g is not None:
            g.text = fmt(ln["price"])
        bq = find(el, ".//ram:BilledQuantity")
        bq.text = fmt(ln["qty"])
        amount = q(ln["qty"] * ln["price"])
        find(el, ".//ram:SpecifiedTradeSettlementLineMonetarySummation/ram:LineTotalAmount").text = fmt(amount)
        total += amount
        tx.insert(n + _first_line_index(tx), el)
    st = find(tx, "ram:ApplicableHeaderTradeSettlement")
    tax = find(st, "ram:ApplicableTradeTax")
    rate = Decimal(find(tax, "ram:RateApplicablePercent").text)
    vat_amount = q(total * rate / 100)
    find(tax, "ram:BasisAmount").text = fmt(total)
    find(tax, "ram:CalculatedAmount").text = fmt(vat_amount)
    s = find(st, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    grand = total + vat_amount
    for tag, val in [("LineTotalAmount", total), ("TaxBasisTotalAmount", total), ("TaxTotalAmount", vat_amount),
                     ("GrandTotalAmount", grand), ("DuePayableAmount", grand)]:
        e = find(s, f"ram:{tag}")
        if e is not None:
            e.text = fmt(val)
    ET.indent(tree, "    ")
    buf = io.BytesIO()
    tree.write(buf, encoding="UTF-8", xml_declaration=True)
    return buf.getvalue() + b"\n"


def _first_line_index(tx) -> int:
    kids = list(tx)
    for i, k in enumerate(kids):
        if k.tag.endswith("ApplicableHeaderTradeAgreement"):
            return i
    return 0


def _copy(el):
    return ET.fromstring(ET.tostring(el))


def base_lines(base: str) -> list[dict]:
    root = ET.parse(SRC / f"{base}-INVOICE_uncefact.xml").getroot()
    out = []
    for i, el in enumerate(root.iter(f"{{{RAM}}}IncludedSupplyChainTradeLineItem")):
        sid = find(el, "ram:SpecifiedTradeProduct/ram:SellerAssignedID")
        bq = find(el, ".//ram:BilledQuantity")
        out.append(dict(src=i, line_id=find(el, "ram:AssociatedDocumentLineDocument/ram:LineID").text,
                        name=find(el, "ram:SpecifiedTradeProduct/ram:Name").text,
                        seller_id=sid.text if sid is not None else "",
                        qty=Decimal(bq.text), unit=bq.get("unitCode"),
                        price=Decimal(find(el, ".//ram:NetPriceProductTradePrice/ram:ChargeAmount").text)))
    return out


def main() -> None:
    (OUT / "invoices").mkdir(parents=True, exist_ok=True)
    for old in (OUT / "invoices").glob("*.xml"):
        old.unlink()
    SEED.mkdir(parents=True, exist_ok=True)
    suppliers, pos, items, receipts, prior, prior_items, cases = [], [], [], [], [], [], []
    po_no = 4500000100
    for b_idx, (base, spec) in enumerate(BASES.items(), start=1):
        sid = f"S{b_idx:03d}"
        sup = dict(ID=sid, name=spec["supplier"], vat=vat(b_idx), iban=iban("37050198", 1000 + b_idx),
                   iban2=iban("20041133", 5000 + b_idx))
        suppliers.append(sup)
        lines = base_lines(base)
        assert len(lines) == len(spec["po"]), base
        for scen in SCENARIOS:
            if scen == "split" and not any(ln["qty"] >= 2 for ln in lines):
                continue
            po_no += 1
            po_id = str(po_no)
            case = f"{base}-{scen}"
            exact = scen == "exact"
            # purchase order: one item per invoice line, then the received distractors
            po_items = []
            for i, ln in enumerate(lines):
                po_items.append(dict(itemNo=(i + 1) * 10, description=ln["name"] if exact else spec["po"][i],
                                     supplierPartNo=ln["seller_id"] if exact else "", quantity=ln["qty"],
                                     unit=ln["unit"], netPrice=ln["price"]))
            if not exact:
                for j, (d, qty, unit, price) in enumerate(spec["distract"]):
                    po_items.append(dict(itemNo=(len(lines) + j + 1) * 10, description=d, supplierPartNo="",
                                         quantity=Decimal(qty), unit=unit, netPrice=Decimal(price)))
            # what the supplier bills
            inv = [dict(ln, drop_seller_id=False) for ln in lines]
            truth = {ln["line_id"]: (i + 1) * 10 for i, ln in enumerate(lines)}
            received = {it["itemNo"]: it["quantity"] for it in po_items}
            ibans = [sup["iban"], sup["iban2"]]
            inv_no = f"RE-{b_idx:02d}{SCENARIOS.index(scen):02d}-2026"
            k = max(range(len(lines)), key=lambda i: (lines[i]["qty"] * lines[i]["price"], -i))  # main line
            if scen == "split":
                k = next(i for i, ln in enumerate(lines) if ln["qty"] >= 2)
                a = (lines[k]["qty"] / 2).to_integral_value(ROUND_HALF_UP)
                first = dict(inv[k], qty=a, line_id=lines[k]["line_id"] + "-1")
                second = dict(inv[k], qty=lines[k]["qty"] - a, line_id=lines[k]["line_id"] + "-2")
                truth.pop(lines[k]["line_id"])
                truth[first["line_id"]] = truth[second["line_id"]] = (k + 1) * 10
                inv[k:k + 1] = [first, second]
            elif scen == "partial_receipt":
                received[(k + 1) * 10] = lines[k]["qty"] - 1
            elif scen == "price_small":
                inv[k] = dict(inv[k], price=q(lines[k]["price"] * Decimal("1.015")))
            elif scen == "price_large":
                inv[k] = dict(inv[k], price=q(lines[k]["price"] * Decimal("1.06")))
            elif scen == "extra_line":
                extra = dict(inv[0], line_id="9990", name="Mindermengenzuschlag", seller_id="", drop_seller_id=True,
                             qty=Decimal(1), price=Decimal("15.00"), unit=inv[0]["unit"])
                inv.append(extra)
                truth["9990"] = None
            elif scen == "prior_invoice":
                pid = f"P{po_id}"
                amt = q(lines[k]["qty"] * lines[k]["price"])
                prior.append(dict(ID=pid, supplier_ID=sid, invoiceNumber=f"RE-{b_idx:02d}99-2026", po_ID=po_id,
                                  netAmount=amt, grossAmount=amt, iban=sup["iban"], status="posted"))
                prior_items.append(dict(invoice_ID=pid, lineNo=1, lineId="1", poItemNo=(k + 1) * 10,
                                        description=lines[k]["name"], quantity=lines[k]["qty"], unit=lines[k]["unit"],
                                        netPrice=lines[k]["price"], netAmount=amt))
            elif scen == "duplicate":
                pid = f"P{po_id}"
                amt = sum(q(ln["qty"] * ln["price"]) for ln in lines)
                prior.append(dict(ID=pid, supplier_ID=sid, invoiceNumber=inv_no, po_ID=f"{po_no - 1}",
                                  netAmount=amt, grossAmount=amt, iban=sup["iban"], status="posted"))
            elif scen == "bank_changed":
                ibans = [iban("10010010", 900000 + b_idx), sup["iban2"]]
            xml = make_invoice(base, case, dict(name=sup["name"], vat=sup["vat"]), po_id, inv_no, inv, ibans)
            (OUT / "invoices" / f"{case}.xml").write_bytes(xml)
            pos.append(dict(ID=po_id, supplier_ID=sid, orderDate="2026-10-15", currency="EUR"))
            for it in po_items:
                items.append(dict(po_ID=po_id, **it))
                if received[it["itemNo"]] > 0:
                    receipts.append(dict(ID=f"GR{po_id}-{it['itemNo']}", po_ID=po_id, itemNo=it["itemNo"],
                                         quantity=received[it["itemNo"]], postingDate="2026-11-02"))
            cases.append(dict(case=case, base=base, scenario=scen, file=f"invoices/{case}.xml", po=po_id,
                              supplier=sid, expected=EXPECT[scen], reason=REASON.get(scen),
                              lines={k2: v for k2, v in truth.items()}))
    _csv("Suppliers", suppliers, ["ID", "name", "vat", "iban", "iban2"])
    _csv("PurchaseOrders", pos, ["ID", "supplier_ID", "orderDate", "currency"])
    _csv("PurchaseOrderItems", items, ["po_ID", "itemNo", "description", "supplierPartNo", "quantity", "unit", "netPrice"])
    _csv("GoodsReceipts", receipts, ["ID", "po_ID", "itemNo", "quantity", "postingDate"])
    _csv("SupplierInvoices", prior, ["ID", "supplier_ID", "invoiceNumber", "po_ID", "netAmount", "grossAmount", "iban", "status"])
    _csv("SupplierInvoiceItems", prior_items, ["invoice_ID", "lineNo", "lineId", "poItemNo", "description", "quantity",
                                               "unit", "netPrice", "netAmount"])
    with open(OUT / "cases.jsonl", "w") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False, sort_keys=True) + "\n")
    print(f"{len(cases)} cases, {len(suppliers)} suppliers, {len(pos)} purchase orders")


def _csv(name: str, rows: list[dict], cols: list[str]) -> None:
    with open(SEED / f"ap-{name}.csv", "w", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            w.writerow([fmt(r[c]) if isinstance(r[c], Decimal) else r[c] for c in cols])


if __name__ == "__main__":
    main()
