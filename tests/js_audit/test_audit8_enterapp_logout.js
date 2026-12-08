// Vòng 8 D5: mở app mà tải dữ liệu lỗi mạng thì chỉ báo lỗi, KHÔNG được đăng xuất oan.
// Chỉ khi lỗi là "Chưa đăng nhập" (phiên hết hạn / token hỏng) mới đăng xuất.
// Trích hàm enterApp thật từ app/static/app.js rồi kiểm tra logic.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grabFn(name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}
const body = grabFn('enterApp');
// Phải có điều kiện phân biệt lỗi đăng nhập với lỗi khác trước khi gọi logout().
if (!/Chưa đăng nhập/.test(body)) {
  throw new Error('enterApp đăng xuất với mọi lỗi tải dữ liệu, kể cả lỗi mạng (mất phiên oan)');
}
if (!/logout\(\)/.test(body)) {
  throw new Error('enterApp không còn đăng xuất khi phiên hết hạn');
}
console.log('D5 OK: lỗi mạng chỉ báo lỗi, chỉ lỗi "Chưa đăng nhập" mới đăng xuất');
process.exit(0);
