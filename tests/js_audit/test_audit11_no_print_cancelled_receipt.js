// Vòng 11 F3: nút "In biên nhận" đã ẩn với hóa đơn đã hủy ở bảng hóa đơn
// (vòng 10), nhưng hàm printReceipt vẫn in được nếu tab cũ gọi thẳng.
// Hàm phải tự chặn hóa đơn đã hủy thay vì in biên nhận cho hóa đơn vô hiệu.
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
const body = grabFn('printReceipt');
if (!/cancelled/.test(body)) {
  throw new Error('printReceipt không kiểm tra hóa đơn đã hủy — gọi thẳng vẫn in được biên nhận vô hiệu');
}
console.log('F3 OK: printReceipt chặn hóa đơn đã hủy');
process.exit(0);
