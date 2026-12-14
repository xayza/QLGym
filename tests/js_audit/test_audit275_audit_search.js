// Vòng 275 — cài đặt: tìm trong nhật ký thao tác theo người/nội dung,
// khỏi cuộn cả danh sách khi truy một thao tác.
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
check('search input', html.includes('id="auditSearch"'), true);
check('filter', src.includes("$('#auditSearch')"), true);
check('logout clear', src.includes("'#auditSearch'"), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit275 audit search');
