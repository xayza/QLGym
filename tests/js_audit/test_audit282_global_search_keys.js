// Vòng 282 — JS/tìm nhanh: Esc đóng kết quả tìm hội viên, mũi tên
// xuống nhảy vào kết quả đầu để chọn bằng bàn phím.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const from = src.indexOf("$('#globalSearch').addEventListener('keydown'");
const fn = src.slice(from, src.indexOf("document.addEventListener('click'", from));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('escape closes', fn.includes("event.key === 'Escape'"), true);
check('arrow down focuses', fn.includes("event.key === 'ArrowDown'"), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit282 global search keys');
