using ap as db from '../db/schema';

// OData V4 service at /odata/v4/invoice. Authorization and the three-way match checks live here,
// in the ERP, independent of what the agent decides:
//   APAgent : read suppliers, orders, receipts and invoices; create invoices (always parked);
//             post an invoice only if the ERP found no block and it is below the auto-post limit
//   APClerk : read everything, post (also blocked invoices, with a note) or reject parked invoices
@requires: 'authenticated-user'
service InvoiceService @(path: '/odata/v4/invoice') {

  @readonly @restrict: [{ grant: 'READ', to: ['APAgent', 'APClerk'] }]
  entity Suppliers          as projection on db.Suppliers;

  @readonly @restrict: [{ grant: 'READ', to: ['APAgent', 'APClerk'] }]
  entity PurchaseOrders     as projection on db.PurchaseOrders;

  @readonly @restrict: [{ grant: 'READ', to: ['APAgent', 'APClerk'] }]
  entity PurchaseOrderItems as projection on db.PurchaseOrderItems;

  @readonly @restrict: [{ grant: 'READ', to: ['APAgent', 'APClerk'] }]
  entity GoodsReceipts      as projection on db.GoodsReceipts;

  @restrict: [
    { grant: ['READ', 'CREATE', 'post'], to: 'APAgent' },
    { grant: ['READ', 'post', 'reject'], to: 'APClerk' }
  ]
  entity SupplierInvoices   as projection on db.SupplierInvoices actions {
    action post(note : String) returns SupplierInvoices;
    action reject(reason : String) returns SupplierInvoices;
  };

  @readonly @restrict: [{ grant: 'READ', to: ['APAgent', 'APClerk'] }]
  entity SupplierInvoiceItems as projection on db.SupplierInvoiceItems;

  // open quantity per order item: received minus already invoiced (parked or posted)
  @restrict: [{ to: ['APAgent', 'APClerk'] }]
  function openItems(po : String) returns array of {
    itemNo : Integer; description : String; supplierPartNo : String; unit : String;
    netPrice : Decimal; ordered : Decimal; received : Decimal; invoiced : Decimal;
  };
}
