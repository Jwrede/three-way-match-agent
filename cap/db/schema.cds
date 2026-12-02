namespace ap;

entity Suppliers {
  key ID     : String(10);
      name   : String(100);
      vat    : String(20);
      iban   : String(34);   // bank accounts on file; payment goes only to these
      iban2  : String(34);
}

entity PurchaseOrders {
  key ID        : String(10);
      supplier  : Association to Suppliers;
      orderDate : Date;
      currency  : String(3);
      items     : Composition of many PurchaseOrderItems on items.po = $self;
}

entity PurchaseOrderItems {
  key po             : Association to PurchaseOrders;
  key itemNo         : Integer;
      description    : String(200);
      supplierPartNo : String(40);
      quantity       : Decimal(13, 3);
      unit           : String(3);   // UN/ECE Rec 20
      netPrice       : Decimal(15, 2);
}

// goods receipt or service entry for one order item
entity GoodsReceipts {
  key ID          : String(30);
      po          : Association to PurchaseOrders;
      itemNo      : Integer;
      quantity    : Decimal(13, 3);
      postingDate : Date;
}

entity SupplierInvoices {
  key ID            : String(36);
      supplier      : Association to Suppliers;
      invoiceNumber : String(40);
      po            : Association to PurchaseOrders;
      invoiceDate   : Date;
      netAmount     : Decimal(15, 2);
      grossAmount   : Decimal(15, 2);
      iban          : String(34);
      status        : String(10);   // parked | posted | rejected
      blocks        : LargeString;  // JSON list of {line, kind, detail} set by the ERP on create
      agentNote     : LargeString;  // why the agent parked it (e.g. unassigned lines)
      createdBy     : String(40);
      postedBy      : String(40);
      postedAt      : Timestamp;
      decisionNote  : String(500);
      items         : Composition of many SupplierInvoiceItems on items.invoice = $self;
}

entity SupplierInvoiceItems {
  key invoice     : Association to SupplierInvoices;
  key lineNo      : Integer;
      lineId      : String(40);     // BT-126 invoice line identifier
      poItemNo    : Integer;        // null = not assigned to an order item
      description : String(200);
      quantity    : Decimal(13, 3);
      unit        : String(3);
      netPrice    : Decimal(15, 2);
      netAmount   : Decimal(15, 2);
}
