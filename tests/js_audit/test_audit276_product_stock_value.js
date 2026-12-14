// Vòng 276 — sản phẩm/POS: hiện giá trị tồn kho từng sản phẩm dưới
// số tồn để biết vốn đang nằm ở hàng nào.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function renderPos'),
  src.indexOf('async function cancelSale'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('stock value', fn.includes('Tồn kho trị giá'), true);
check('price times stock', fn.includes('nonnegativeInt(p.price_vnd) * nonnegativeInt(p.stock)'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit276 product stock value');
