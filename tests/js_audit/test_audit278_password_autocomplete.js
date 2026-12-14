// Vòng 278 — phân quyền/bảo mật: ô mật khẩu tài khoản có
// autocomplete new-password để trình duyệt không điền mật khẩu cũ
// của admin vào form tạo/sửa tài khoản nhân viên.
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
const count = (src.match(/autocomplete="new-password"/g) || []).length;
check('new+edit user password autocomplete', count >= 2, true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit278 password autocomplete');
