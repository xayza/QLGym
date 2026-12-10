// Vòng 14, mục 4: nhật ký thao tác của hệ thống (SePay tự động thu,
// đăng nhập sai, mở khóa) có user_id NULL nên trang Tài khoản hiện ô
// người làm trống trơn — phải hiện "Hệ thống" cho rõ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const idx = src.indexOf('auditList');
if (idx < 0) throw new Error('không tìm thấy chỗ hiển thị nhật ký thao tác');
const body = src.slice(idx, idx + 1200);
if (!/cleanLegacyText\(item\.username\) \|\| 'Hệ thống'/.test(body)) {
  throw new Error('nhật ký thao tác hệ thống hiện người làm trống — phải hiện "Hệ thống"');
}
console.log('OK: nhật ký thao tác hệ thống hiện người làm là "Hệ thống"');
process.exit(0);
