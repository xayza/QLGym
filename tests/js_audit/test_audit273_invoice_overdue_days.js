// Vòng 273 — tiền/hóa đơn: nợ quá hạn hiện số ngày quá hạn ngay dưới
// hạn thu để ưu tiên nhắc nợ cũ trước.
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
check('helper', src.includes('function invoiceOverdueText'), true);
check('shown', src.includes('invoiceOverdueText'), true);
check('label', src.includes('quá hạn ${days} ngày'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit273 invoice overdue days');
