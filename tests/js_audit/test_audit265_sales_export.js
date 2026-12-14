// Vòng 265 — tìm kiếm/CSV: xuất CSV bán hàng POS để đối soát doanh
// thu quầy, đủ lịch sử không chỉ 100 đơn gần nhất trên giao diện.
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');
const server = fs.readFileSync(
  path.resolve(__dirname, '../../app/server.py'), 'utf8');
const services = fs.readFileSync(
  path.resolve(__dirname, '../../app/services.py'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('sales export button', html.includes("exportCsv('sales')"), true);
check('sales export columns', server.includes('"sales": ['), true);
check('sales export all rows', server.includes('list_sales(conn, limit=None)'), true);
check('list_sales limit param', /def list_sales\(conn: sqlite3\.Connection,\s*limit: int \| None = 100\)/.test(services), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit265 sales export');
