// Vòng 250 — cài đặt: lưu VietQR/DAHAHI lỗi version (máy khác vừa
// sửa) phải tải lại version mới giữ nội dung đang gõ để lưu lại.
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
const vietqr = src.slice(src.indexOf('async function saveVietqr'),
  src.indexOf('function fillVietqrForm'));
check('vietqr error reloads', /catch[\s\S]*loadAll/.test(vietqr), true);
const dahahi = src.slice(src.indexOf('async function saveDahahi'),
  src.indexOf("$('#dahahiForm').addEventListener('submit'"));
check('dahahi error reloads', /catch[\s\S]*loadAll/.test(dahahi), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit250 settings version');
