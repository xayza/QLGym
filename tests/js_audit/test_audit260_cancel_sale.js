// Vòng 260 — POS: admin hủy đơn bán nhầm ngay trong lịch sử bán
// (backend cancel_sale hoàn kho đã có, giao diện chưa có nút).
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
check('cancel sale function', src.includes('async function cancelSale'), true);
const fn = src.slice(src.indexOf('function renderPos'),
  src.indexOf('function dayTicketSearchText'));
check('sales table action column', fn.includes("'Thao tác'"), true);
check('admin cancel button', fn.includes('cancelSale(${legacyId(s.id)})'), true);
check('product price no plan unit helper', fn.includes('planUnitPriceText(p)'), false);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit260 cancel sale');
