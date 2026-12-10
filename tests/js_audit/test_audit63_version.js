// Vòng 63: form sửa sản phẩm/tài khoản và form cài đặt VietQR/DAHAHI
// phải gửi kèm version lúc mở/điền form (khóa lạc quan) để máy chủ chặn
// ghi đè khi quầy/admin khác đã sửa trước (tồn kho, vai trò, số tài
// khoản nhận tiền, kết nối máy quét).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
for (const needle of [
  'name="expected_version" value="${product.version === null',
  'expected_version: data.expected_version',
  'name="expected_version" value="${nonnegativeInt(u.version)}',
  "expected_version: $('#vietqrBank').dataset.version",
  "$('#vietqrBank').dataset.version = v.version",
  'form.dataset.version = settings.version',
  'data.expected_version = form.dataset.version',
]) {
  if (!src.includes(needle)) {
    throw new Error('app.js thiếu khóa lạc quan: ' + needle);
  }
}
console.log('BR1-BR3 OK: form sản phẩm/tài khoản/cài đặt gửi kèm expected_version');
process.exit(0);
