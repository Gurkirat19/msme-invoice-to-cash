// Demo fallback data — clearly labelled in the UI whenever the Django API
// is unreachable. Figures mirror the seeded demo organisation's shape.
export const demo = {
  organization: 'Shree Ganesh Polymers',
  currentUser: { username: 'owner@demo.in', email: 'owner@demo.in', role: 'owner', is_owner: true },
  dashboard: {
    organization: 'Shree Ganesh Polymers',
    outstanding: '1784200', overdue: '768500', dso_days: 104, review_queue: 1,
    ageing: {
      current: { amount: '1015700', count: 6 },
      '1-30': { amount: '412000', count: 3 },
      '31-60': { amount: '228500', count: 2 },
      '61-90': { amount: '84000', count: 1 },
      '90+': { amount: '44000', count: 1 },
    },
  },
  invoices: [
    { id: 1, invoice_number: 'SGP/2026/1041', buyer_name: 'Pune Auto Components', buyer: 1, invoice_date: '2026-09-18', due_date: '2026-11-02', total: '486200', amount_paid: '0', balance: '486200', status: 'overdue', days_overdue: 39, extraction: { confidence: { total: .97, buyer_name: .94 } }, source_text: 'Pune Auto Components\nGSTIN 27AAECP4821L1Z6\nInvoice SGP/2026/1041\nGrand Total: Rs. 4,86,200' },
    { id: 2, invoice_number: 'SGP/2026/1044', buyer_name: 'Nashik Packaging Industries', buyer: 2, invoice_date: '2026-10-04', due_date: '2026-11-18', total: '282300', amount_paid: '100000', balance: '182300', status: 'overdue', days_overdue: 23, extraction: { confidence: { total: .96 } }, source_text: '' },
    { id: 3, invoice_number: 'SGP/2026/1049', buyer_name: 'Kolhapur Foundry Works', buyer: 3, invoice_date: '2026-10-21', due_date: '2026-12-05', total: '198750', amount_paid: '0', balance: '198750', status: 'overdue', days_overdue: 6, extraction: { confidence: { total: .93 } }, source_text: '' },
    { id: 4, invoice_number: 'SGP/2026/1052', buyer_name: 'Aurangabad Electricals', buyer: 4, invoice_date: '2026-11-02', due_date: '2026-12-17', total: '356400', amount_paid: '0', balance: '356400', status: 'issued', days_overdue: 0, extraction: { confidence: { total: .98 } }, source_text: '' },
    { id: 5, invoice_number: 'SGP/2026/1055', buyer_name: 'Satara Agro Processors', buyer: 5, invoice_date: '2026-11-09', due_date: '2026-12-24', total: '141900', amount_paid: '50000', balance: '91900', status: 'part_paid', days_overdue: 0, extraction: { confidence: { total: .95 } }, source_text: '' },
    { id: 6, invoice_number: 'SGP/2026/1058', buyer_name: 'Mumbai Retail Chain', buyer: 6, invoice_date: '2026-11-14', due_date: '2026-12-29', total: '229600', amount_paid: '0', balance: '229600', status: 'review', days_overdue: 0, extraction: { confidence: { invoice_number: .97, buyer_name: .9, total: .55 } }, source_text: 'Mumbai Retail Chain\nInvoice SGP/2026/1058\nTotal (incl. GST): 2,29,600?\nCGST 9% / SGST 9%' },
    { id: 7, invoice_number: 'SGP/2026/1036', buyer_name: 'Pune Auto Components', buyer: 1, invoice_date: '2026-08-29', due_date: '2026-10-13', total: '312000', amount_paid: '312000', balance: '0', status: 'paid', days_overdue: 0, extraction: { confidence: { total: .99 } }, source_text: '' },
    { id: 8, invoice_number: 'SGP/2026/1061', buyer_name: 'Indore Polymer Traders', buyer: 7, invoice_date: '2026-11-25', due_date: '2027-01-09', total: '238850', amount_paid: '0', balance: '238850', status: 'issued', days_overdue: 0, extraction: { confidence: { total: .94 } }, source_text: '' },
  ],
  buyers: [
    { id: 1, name: 'Pune Auto Components', city: 'Pune', gstin: '27AAECP4821L1Z6', credit_days: 45, email: 'accounts@puneauto.example', phone: '+91 98220 41001' },
    { id: 2, name: 'Nashik Packaging Industries', city: 'Nashik', gstin: '27AAGCN7712P1Z3', credit_days: 45, email: 'pay@nashikpack.example', phone: '+91 98220 41002' },
    { id: 3, name: 'Kolhapur Foundry Works', city: 'Kolhapur', gstin: '27AAECK3390M1Z8', credit_days: 30, email: 'finance@kfw.example', phone: '+91 98220 41003' },
    { id: 4, name: 'Aurangabad Electricals', city: 'Chhatrapati Sambhajinagar', gstin: '27AAECA5561R1Z2', credit_days: 45, email: 'ap@aurelec.example', phone: '+91 98220 41004' },
    { id: 5, name: 'Satara Agro Processors', city: 'Satara', gstin: '27AAGCS9024K1Z7', credit_days: 45, email: 'office@sataraagro.example', phone: '+91 98220 41005' },
    { id: 6, name: 'Mumbai Retail Chain', city: 'Mumbai', gstin: '27AAECM1187Q1Z4', credit_days: 45, email: 'vendor@mrc.example', phone: '+91 98220 41006' },
    { id: 7, name: 'Indore Polymer Traders', city: 'Indore', gstin: '23AAECI6642N1Z9', credit_days: 45, email: 'pay@indorepoly.example', phone: '+91 98220 41007' },
  ],
  risks: [
    { buyer: 'Pune Auto Components', score: 82, level: 'high', reasons: ['39 days overdue', '₹4.86L concentrated in one buyer', 'pays 2.1× credit terms'] },
    { buyer: 'Nashik Packaging Industries', score: 64, level: 'medium', reasons: ['part-paid, balance ageing', 'two late settlements'] },
    { buyer: 'Kolhapur Foundry Works', score: 51, level: 'medium', reasons: ['6 days overdue', '30-day terms breached'] },
    { buyer: 'Aurangabad Electricals', score: 28, level: 'low', reasons: ['within terms', 'clean payment history'] },
    { buyer: 'Indore Polymer Traders', score: 22, level: 'low', reasons: ['within terms'] },
  ],
  transactions: [
    { id: 1, txn_date: '2026-12-08', amount: '312000', narration: 'NEFT PUNE AUTO COMPONENTS SGP/2026/1036', reference: 'UTR639201884', status: 'suggested', match_confidence: 1.0, match_reasons: ['exact amount', 'invoice number in narration'], matched_invoice: 7 },
    { id: 2, txn_date: '2026-12-09', amount: '50000', narration: 'UPI SATARA AGRO PART PAYMENT', reference: 'UPI581204773', status: 'suggested', match_confidence: .54, match_reasons: ['payer name similarity', 'part-payment amount'], matched_invoice: 5 },
    { id: 3, txn_date: '2026-12-10', amount: '12500', narration: 'IMPS UNKNOWN SENDER', reference: 'IMPS992817', status: 'unmatched', match_confidence: 0, match_reasons: [], matched_invoice: null },
    { id: 4, txn_date: '2026-12-05', amount: '100000', narration: 'RTGS NASHIK PACKAGING ADVANCE', reference: 'RTGS7712093', status: 'matched', match_confidence: .91, match_reasons: ['confirmed by accountant'], matched_invoice: 2 },
  ],
  followups: [
    { id: 1, invoice: 1, level: 3, status: 'draft', subject: 'SGP/2026/1041 is 39 days past due — payment plan requested', body: 'Dear Pune Auto Components team,\n\nInvoice SGP/2026/1041 for ₹4,86,200 was due on 2 Nov 2026 under our 45-day terms. Please confirm a payment date this week, or propose a written plan. Continued delay may require us to pause dispatches and pursue MSMED remedies.\n\nRegards,\nShree Ganesh Polymers' },
    { id: 2, invoice: 2, level: 2, status: 'draft', subject: 'Balance reminder — SGP/2026/1044', body: 'Dear Nashik Packaging team,\n\nThank you for the ₹1,00,000 part payment. A balance of ₹1,82,300 on SGP/2026/1044 remains overdue. Please schedule the balance and share the UTR.\n\nRegards,\nShree Ganesh Polymers' },
    { id: 3, invoice: 3, level: 1, status: 'approved', subject: 'Gentle reminder — SGP/2026/1049 due 5 Dec', body: 'Dear Kolhapur Foundry Works,\n\nInvoice SGP/2026/1049 (₹1,98,750) fell due on 5 Dec. Please process payment at the earliest.\n\nRegards,\nShree Ganesh Polymers' },
  ],
  collections: [
    { month: 'Jul', amount: 412000 }, { month: 'Aug', amount: 538000 },
    { month: 'Sep', amount: 476000 }, { month: 'Oct', amount: 621000 },
    { month: 'Nov', amount: 584000 }, { month: 'Dec', amount: 462000 },
  ],
};

export const inr = (v) => {
  const n = Number(v || 0);
  if (Math.abs(n) >= 100000) return `₹${(n / 100000).toFixed(n % 100000 === 0 ? 0 : 2)}L`;
  return '₹' + n.toLocaleString('en-IN');
};
export const inrFull = (v) => '₹' + Number(v || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 });
