// Vòng 280 — đồng thời/hiệu năng: gõ tìm kiếm không render lại cả
// bảng từng phím, chờ gõ xong 150ms mới render một lần.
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
check('debounce helper', src.includes('function scheduleSearchRender'), true);
check('payment debounced', html.includes("scheduleSearchRender('payments')"), true);
check('subscription debounced', html.includes("scheduleSearchRender('subscriptions')"), true);
check('dayticket debounced', html.includes("scheduleSearchRender('daytickets')"), true);
check('audit debounced', html.includes("scheduleSearchRender('audit')"), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit280 search debounce');
