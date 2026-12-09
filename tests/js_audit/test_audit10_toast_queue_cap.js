// Vòng 10 F1: hàng đợi thông báo quét mặt phải có giới hạn — 20 người quét
// trong 5 giây mà xếp hết 20 cái thì hiện liên tiếp hơn 100 giây.
// pollFaceEvents phải cắt hàng đợi còn tối đa 5 cái chờ mới nhất.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const start = src.indexOf('async function pollFaceEventsOnce');
if (start < 0) throw new Error('không tìm thấy pollFaceEvents');
const body = src.slice(start, src.indexOf('\n}\n', start));
if (!/scanToastQueue/.test(body)) {
  throw new Error('pollFaceEvents không dùng hàng đợi scanToastQueue');
}
// Vòng 20: giới hạn chuyển vào trimScanToastQueue (giữ rejected), poll chỉ gọi hàm đó.
if (!/scanToastQueue\.length\s*>\s*\d+/.test(body) && !/slice\(-\d+\)/.test(body) && !/trimScanToastQueue\(state\.scanToastQueue\)/.test(body)) {
  throw new Error('hàng đợi thông báo quét mặt không có giới hạn — 20 lần quét dồn lại hiện hơn 100 giây');
}
console.log('F1 OK: hàng đợi thông báo quét mặt có giới hạn');
process.exit(0);
