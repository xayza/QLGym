// Vòng 5 F1: biên nhận phải có mã hóa đơn và ngày thanh toán.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/const money = [^\n]+/),
  grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
].join('\n');
const state = { invoices: [] };

let written = '';
global.window = {
  open: () => ({
    document: { write: (html) => { written = html; }, close: () => {} },
  }),
};
eval(pieces);

state.invoices = [{
  id: 1, code: 'HD000013', member_name: 'Kiểm Hành Trình', member_code: 'HV0012',
  plan_name: '1 tháng', total_vnd: 300000, discount_vnd: 100000, paid_vnd: 200000,
  debt_vnd: 0, last_paid_at: '2026-12-07 03:55:00',
}];
printReceipt(1);
if (!written.includes('HD000013')) throw new Error('biên nhận thiếu mã hóa đơn HD000013');
if (!written.includes('2026-12-07')) throw new Error('biên nhận thiếu ngày thanh toán 2026-12-07');
console.log('F1 OK: biên nhận có mã hóa đơn và ngày thanh toán');
process.exit(0);
