// Vòng 9 E4: form sửa hội viên/gói/khuyến mại phải gửi kèm version lúc mở
// form (khóa lạc quan) để máy chủ chặn ghi đè khi đã có người sửa trước.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
for (const fn of ['memberForm', 'planForm', 'promotionForm']) {
  const start = src.indexOf('function ' + fn + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + fn);
  // Thân hàm bắt đầu sau ") {" của dòng khai báo (không lấy "{" của
  // tham số mặc định như "member = {}").
  let depth = 0, i = src.indexOf(') {', start) + 2;
  let body = '';
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { body = src.slice(start, i + 1); break; } }
  }
  if (!/expected_version/.test(body)) {
    throw new Error(fn + ' không gửi expected_version — hai người cùng sửa sẽ ghi đè lặng lẽ');
  }
}
console.log('E4 OK: 3 form sửa gửi kèm expected_version');
process.exit(0);
