// Vòng 264 — sao lưu: chưa có bản sao lưu nào phải cảnh báo rõ
// trong hộp sức khỏe dữ liệu, không chỉ hiện "0 bản" lẫn với số khác.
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
const fn = src.slice(src.indexOf('function renderDbHealth'),
  src.indexOf('async function runOptimizeDb'));
check('no-backup warning', fn.includes('Chưa có bản sao lưu'), true);
check('warning pill class', fn.includes("summary-pill debt"), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit264 backup warning');
