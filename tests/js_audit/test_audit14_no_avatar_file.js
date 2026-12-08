// Vòng 14, mục 8: không có form nào trong app có ô tải file ảnh
// (memberForm chỉ có avatar_path ẩn, ảnh mặt lấy từ máy quét) nên nhánh
// đọc avatar_file trong hàm lưu form là mã chết — dọn đi như vòng 9 E6.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
if (/avatar_file/.test(src)) {
  throw new Error('còn nhánh đọc avatar_file trong khi không form nào có ô tải file ảnh');
}
if (/type="file"/.test(src)) {
  throw new Error('còn ô tải file trong app.js');
}
console.log('OK: không còn mã chết avatar_file');
process.exit(0);
