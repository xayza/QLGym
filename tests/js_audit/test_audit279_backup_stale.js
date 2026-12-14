// Vòng 279 — sao lưu/migration: bản sao lưu mới nhất đã cũ hơn 2 ngày
// thì cảnh báo đỏ, không chỉ báo số bản như vẫn an toàn.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function renderDbHealth'),
  src.indexOf('async function runOptimizeDb'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('age calc', fn.includes('backupAgeDays'), true);
check('stale warning', fn.includes('Sao lưu đã cũ'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit279 backup stale');
