// Vòng 9 E3: chuông thông báo phải tự làm mới khi app mở lâu — hiện tại chỉ
// đổi khi loadAll() chạy sau một thao tác lưu. Cần có hẹn giờ hỏi riêng
// /api/notifications rồi vẽ lại chuông.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
if (!/setInterval\([^]*?api\(['"`]\/api\/notifications['"`]\)/s.test(src)) {
  throw new Error('không có hẹn giờ tự hỏi /api/notifications — chuông cũ đi khi app mở lâu');
}
if (!/renderBell\(\)/.test(src.split('setInterval').slice(1).join('setInterval'))) {
  throw new Error('hẹn giờ hỏi thông báo nhưng không vẽ lại chuông');
}
console.log('E3 OK: chuông tự hỏi thông báo định kỳ và vẽ lại');
process.exit(0);
