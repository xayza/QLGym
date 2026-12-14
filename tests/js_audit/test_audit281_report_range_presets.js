// Vòng 281 — thời gian/báo cáo: nút kỳ nhanh 7 ngày, 30 ngày và
// tháng trước, khỏi tự chọn hai ngày mỗi lần xem kỳ gần.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('7d button', html.includes("setReportRange('last7')"), true);
check('30d button', html.includes("setReportRange('last30')"), true);
check('last month button', html.includes("setReportRange('lastMonth')"), true);
check('7d logic', src.includes("kind === 'last7'"), true);
check('last month logic', src.includes("kind === 'lastMonth'"), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit281 report range presets');
