// Vòng 249 — POS: form bán hàng hiện thành tiền cập nhật theo
// sản phẩm × số lượng trước khi lưu.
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
const fn = src.slice(src.indexOf('function newSale'),
  src.indexOf('async function downloadBackup'));
check('sale preview element', fn.includes('salePreview'), true);
check('preview updater', src.includes('function updateSalePreview'), true);
check('quantity updates preview', /quantity[^>]*oninput="updateSalePreview/.test(fn), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit249 sale total');
