// Vòng 5 F2: sau khi thu tiền / check-in tay, hồ sơ hội viên KHÔNG được tự bật lên.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grabFn(name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  // lấy tới dấu } ở đầu dòng đóng hàm (hàm này là 1 khối liền, không lồng hàm khác ở cấp 0)
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}
for (const fn of ['newPayment', 'newCheckin']) {
  const body = grabFn(fn);
  if (body.includes('openMemberDetail')) {
    throw new Error(fn + ' vẫn tự mở hồ sơ hội viên sau khi xong');
  }
}
console.log('F2 OK: thu tiền / check-in xong không tự mở hồ sơ');
process.exit(0);
