// Invoice verification rules of the ERP (three-way match: invoice against purchase order and goods
// receipt). They hold for every caller, so an agent cannot bypass them by calling the OData API
// directly. An invoice is always created as "parked"; every deviation is stored as a block.
const cds = require('@sap/cds')

const PRICE_TOLERANCE = Number(process.env.PRICE_TOLERANCE_PCT || 2) / 100
const AUTO_POST_LIMIT = Number(process.env.AUTO_POST_LIMIT || 25000)
const round = n => Math.round(n * 100) / 100
const r3 = n => Math.round(n * 1000) / 1000

module.exports = class InvoiceService extends cds.ApplicationService {
  init() {
    const { SupplierInvoices } = this.entities
    const db = cds.entities('ap')

    // received and invoiced quantity per order item; excludeInvoice skips the invoice being checked
    const quantities = async (po, excludeInvoice) => {
      const items = await SELECT.from(db.PurchaseOrderItems).where({ po_ID: po }).orderBy('itemNo')
      const gr = await SELECT.from(db.GoodsReceipts).where({ po_ID: po })
      const inv = await SELECT.from(db.SupplierInvoices).columns('ID').where({ po_ID: po, status: { in: ['parked', 'posted'] } })
      const ids = inv.map(i => i.ID).filter(id => id !== excludeInvoice)
      const invItems = ids.length ? await SELECT.from(db.SupplierInvoiceItems).where({ invoice_ID: { in: ids } }) : []
      return items.map(it => ({
        itemNo: it.itemNo, description: it.description, supplierPartNo: it.supplierPartNo || '', unit: it.unit,
        netPrice: Number(it.netPrice), ordered: Number(it.quantity),
        received: r3(gr.filter(g => g.itemNo === it.itemNo).reduce((s, g) => s + Number(g.quantity), 0)),
        invoiced: r3(invItems.filter(x => x.poItemNo === it.itemNo).reduce((s, x) => s + Number(x.quantity), 0))
      }))
    }

    this.on('openItems', async req => {
      const po = await SELECT.one.from(db.PurchaseOrders).where({ ID: req.data.po })
      if (!po) return req.reject(404, `purchase order ${req.data.po} not found`)
      return quantities(req.data.po)
    })

    this.before('CREATE', SupplierInvoices, async req => {
      const d = req.data
      for (const f of ['status', 'blocks', 'postedBy', 'postedAt', 'decisionNote']) delete d[f]
      d.status = 'parked'
      d.createdBy = req.user.id
      if (!d.ID) d.ID = cds.utils.uuid()
      const sup = await SELECT.one.from(db.Suppliers).where({ ID: d.supplier_ID })
      if (!sup) return req.reject(400, `unknown supplier ${d.supplier_ID}`)
      if (!d.invoiceNumber) return req.reject(400, 'invoiceNumber is required')
      const po = await SELECT.one.from(db.PurchaseOrders).where({ ID: d.po_ID })
      if (!po) return req.reject(400, `purchase order ${d.po_ID} not found`)
      if (po.supplier_ID !== sup.ID) return req.reject(400, `purchase order ${po.ID} belongs to supplier ${po.supplier_ID}, not ${sup.ID}`)
      const dup = await SELECT.one.from(db.SupplierInvoices)
        .where({ supplier_ID: sup.ID, invoiceNumber: d.invoiceNumber, status: { '!=': 'rejected' } })
      if (dup) return req.reject(409, `duplicate: invoice ${d.invoiceNumber} of ${sup.ID} already exists (status ${dup.status})`)
      if (!Array.isArray(d.items) || d.items.length === 0) return req.reject(400, 'an invoice needs at least one item')

      const open = Object.fromEntries((await quantities(po.ID)).map(o => [o.itemNo, o]))
      const blocks = []
      const billed = {}
      let total = 0
      d.items.forEach((it, i) => {
        it.lineNo = i + 1
        it.netAmount = round(Number(it.quantity) * Number(it.netPrice))
        total += it.netAmount
      })
      for (const it of d.items) {
        const line = it.lineId || String(it.lineNo)
        if (it.poItemNo === null || it.poItemNo === undefined) {
          blocks.push({ line, kind: 'unplanned', detail: 'line is not assigned to an order item' })
          continue
        }
        const o = open[it.poItemNo]
        if (!o) return req.reject(400, `order ${po.ID} has no item ${it.poItemNo}`)
        if (it.unit !== o.unit) blocks.push({ line, kind: 'unit', detail: `invoiced in ${it.unit}, ordered in ${o.unit}` })
        const dev = (Number(it.netPrice) - o.netPrice) / o.netPrice
        if (dev > PRICE_TOLERANCE) blocks.push({ line, kind: 'price', detail: `net price ${it.netPrice} is ${(dev * 100).toFixed(1)} % above order price ${o.netPrice}` })
        billed[it.poItemNo] = r3((billed[it.poItemNo] || 0) + Number(it.quantity))
        if (o.invoiced + billed[it.poItemNo] > o.received) {
          blocks.push({ line, kind: 'quantity', detail: `item ${o.itemNo}: invoiced ${r3(o.invoiced + billed[it.poItemNo])} (${o.invoiced} earlier), received ${o.received}` })
        }
      }
      if (Math.abs(round(total) - Number(d.netAmount)) > 0.01) blocks.push({ line: null, kind: 'total', detail: `line sum ${round(total)} differs from net amount ${d.netAmount}` })
      if (d.iban !== sup.iban && d.iban !== sup.iban2) blocks.push({ line: null, kind: 'bank', detail: `IBAN ${d.iban} is not on file for ${sup.ID}` })
      d.blocks = JSON.stringify(blocks)
    })

    this.on('post', SupplierInvoices, async req => {
      const ID = keyOf(req)
      const inv = await SELECT.one.from(db.SupplierInvoices).where({ ID })
      if (!inv) return req.reject(404, `invoice ${ID} not found`)
      if (inv.status !== 'parked') return req.reject(409, `invoice ${ID} is ${inv.status}, only parked invoices can be posted`)
      const blocks = JSON.parse(inv.blocks || '[]')
      if (req.user.is('APClerk')) {
        if (blocks.length && !req.data.note) return req.reject(400, 'posting a blocked invoice needs a note')
      } else {
        if (blocks.length) return req.reject(403, `invoice has ${blocks.length} block(s) (${blocks.map(b => b.kind).join(', ')}); needs a clerk`)
        if (inv.agentNote) return req.reject(403, 'the agent parked this invoice for review; needs a clerk')
        if (Number(inv.grossAmount) > AUTO_POST_LIMIT) return req.reject(403, `gross amount ${inv.grossAmount} is above the auto-post limit of ${AUTO_POST_LIMIT}; needs a clerk`)
      }
      await UPDATE(db.SupplierInvoices, ID).with({ status: 'posted', postedBy: req.user.id, postedAt: new Date().toISOString(), decisionNote: req.data.note ?? null })
      return SELECT.one.from(db.SupplierInvoices).where({ ID })
    })

    this.on('reject', SupplierInvoices, async req => {
      const ID = keyOf(req)
      const inv = await SELECT.one.from(db.SupplierInvoices).where({ ID })
      if (!inv) return req.reject(404, `invoice ${ID} not found`)
      if (inv.status !== 'parked') return req.reject(409, `invoice ${ID} is ${inv.status}, only parked invoices can be rejected`)
      if (!req.data.reason) return req.reject(400, 'a reason is required')
      await UPDATE(db.SupplierInvoices, ID).with({ status: 'rejected', postedBy: req.user.id, postedAt: new Date().toISOString(), decisionNote: req.data.reason })
      return SELECT.one.from(db.SupplierInvoices).where({ ID })
    })

    return super.init()
  }
}

function keyOf(req) {
  const p = req.params[0]
  return typeof p === 'object' ? p.ID : p
}
