"""Read the fields a three-way match needs from an XRechnung / ZUGFeRD invoice in CII syntax."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

NS = {"rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
      "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"}


@dataclass
class Line:
    line_id: str          # BT-126
    name: str             # BT-153
    seller_id: str        # BT-155 seller's item identifier ("" if absent)
    quantity: Decimal     # BT-129
    unit: str             # BT-130
    net_price: Decimal    # BT-146


@dataclass
class Invoice:
    number: str           # BT-1
    type_code: str        # BT-3
    issue_date: str       # BT-2, YYYY-MM-DD
    currency: str
    seller_name: str
    seller_vat: str       # BT-31
    po_ref: str           # BT-13 purchase order reference ("" if absent)
    ibans: list[str]
    net_total: Decimal    # BT-109
    grand_total: Decimal  # BT-112
    lines: list[Line] = field(default_factory=list)


class InvoiceError(ValueError):
    pass


def _t(el, path: str) -> str:
    x = el.find(path, NS)
    return (x.text or "").strip() if x is not None else ""


def read(path: str | Path) -> Invoice:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise InvoiceError(f"{path}: not XML ({e})") from None
    if root.tag != f"{{{NS['rsm']}}}CrossIndustryInvoice":
        raise InvoiceError(f"{path}: not a CII invoice (root {root.tag})")
    tx = root.find("rsm:SupplyChainTradeTransaction", NS)
    agr = tx.find("ram:ApplicableHeaderTradeAgreement", NS)
    st = tx.find("ram:ApplicableHeaderTradeSettlement", NS)
    vat = ""
    for reg in agr.findall("ram:SellerTradeParty/ram:SpecifiedTaxRegistration/ram:ID", NS):
        if reg.get("schemeID") == "VA":
            vat = (reg.text or "").replace(" ", "")
    d = ""
    for el in root.find("rsm:ExchangedDocument", NS).iter():
        if el.tag.endswith("DateTimeString") and el.get("format") == "102":
            s = el.text.strip()
            d = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
            break
    lines = []
    for el in tx.findall("ram:IncludedSupplyChainTradeLineItem", NS):
        bq = el.find(".//ram:BilledQuantity", NS)
        lines.append(Line(
            line_id=_t(el, "ram:AssociatedDocumentLineDocument/ram:LineID"),
            name=_t(el, "ram:SpecifiedTradeProduct/ram:Name"),
            seller_id=_t(el, "ram:SpecifiedTradeProduct/ram:SellerAssignedID"),
            quantity=Decimal(bq.text.strip()), unit=bq.get("unitCode", ""),
            net_price=Decimal(_t(el, ".//ram:NetPriceProductTradePrice/ram:ChargeAmount"))))
    summ = st.find("ram:SpecifiedTradeSettlementHeaderMonetarySummation", NS)
    return Invoice(
        number=_t(root, "rsm:ExchangedDocument/ram:ID"), type_code=_t(root, "rsm:ExchangedDocument/ram:TypeCode"),
        issue_date=d, currency=_t(st, "ram:InvoiceCurrencyCode"),
        seller_name=_t(agr, "ram:SellerTradeParty/ram:Name"), seller_vat=vat,
        po_ref=_t(agr, "ram:BuyerOrderReferencedDocument/ram:IssuerAssignedID"),
        ibans=[(x.text or "").strip() for x in st.iter(f"{{{NS['ram']}}}IBANID")],
        net_total=Decimal(_t(summ, "ram:TaxBasisTotalAmount") or _t(summ, "ram:LineTotalAmount")),
        grand_total=Decimal(_t(summ, "ram:GrandTotalAmount")), lines=lines)
