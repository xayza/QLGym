// Vòng 9 E2: 3 lần quét mặt liên tiếp thì phải thông báo đủ cả 3, không được
// chỉ hiện lần cuối (pollFaceEvents chỉ lấy events[0], showScanToast ghi đè).
// pollFaceEvents phải gom mọi sự kiện mới (id > lastFaceEventId) và đưa vào
// hàng đợi; showScanToast phải hiện lần lượt từng cái trong hàng đợi.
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
const poll = grabFn('pollFaceEvents');
if (/const latest = events\[0\]/.test(poll) && !/filter/.test(poll)) {
  throw new Error('pollFaceEvents chỉ lấy events[0] — các lần quét trước trong cùng đợt poll bị mất');
}
if (!/scanToastQueue|toastQueue/.test(src)) {
  throw new Error('không có hàng đợi thông báo quét mặt — 3 lần quét liên tiếp chỉ hiện lần cuối');
}
const toast = grabFn('showScanToast');
if (!/Queue|queue/.test(toast) && !/showNextScanToast|nextScanToast/.test(src)) {
  throw new Error('showScanToast không xử lý hàng đợi — thông báo sau không được hiện lần lượt');
}
console.log('E2 OK: quét mặt liên tiếp được xếp hàng đợi và hiện đủ từng cái');
process.exit(0);
