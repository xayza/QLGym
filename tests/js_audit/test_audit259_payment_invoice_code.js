// Vòng 259 — tiền/hóa đơn: lịch sử thu hiện mã hóa đơn của từng
// phiếu thu để đối chiếu, không chỉ tìm được bằng mã rồi không thấy mã.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
const fn = src.slice(src.indexOf("table($('#paymentsTable')"),
  src.indexOf('function renderCheckins'));
check('payment row shows invoice code',
  fn.includes('invoiceCodeText(p.invoice_code, p.invoice_id)'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit259 payment invoice code');
