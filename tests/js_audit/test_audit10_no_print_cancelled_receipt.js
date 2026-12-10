// Vòng 10 F3: nút "In biên nhận" không được hiện với hóa đơn đã hủy — in
// biên nhận cho hóa đơn đã hủy là gây hiểu lầm (hóa đơn đã vô hiệu, tiền đã
// hoàn lại ghi ở chỗ khác).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const start = src.indexOf('printReceipt(${legacyId(i.id)})');
if (start < 0) throw new Error('không tìm thấy nút In biên nhận trong bảng hóa đơn');
const window_ = src.slice(Math.max(0, start - 400), start + 120);
if (!/cancelled/.test(window_)) {
  throw new Error('nút In biên nhận hiện cả với hóa đơn đã hủy — phải ẩn khi status là cancelled');
}
console.log('F3 OK: hóa đơn đã hủy không còn nút In biên nhận');
process.exit(0);
