// Vòng 9 E1: form VietQR phải hiện thông tin đã lưu; bấm Lưu từ form trống
// sẽ XÓA ngân hàng/số tài khoản (fillVietqrForm không ai gọi).
// renderAll (chạy sau mỗi lần tải dữ liệu) phải gọi fillVietqrForm().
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
const body = grabFn('renderAll');
if (!/fillVietqrForm\(\)/.test(body)) {
  throw new Error('renderAll không gọi fillVietqrForm() — form VietQR luôn trống, bấm Lưu sẽ xóa cài đặt đã lưu');
}
// Cài đặt tải về nằm ở state.vietqrSettings (loadAll gán); fillVietqrForm
// phải đọc đúng khóa này, không đọc state.vietqr (chỉ có sau khi bấm Lưu
// trong phiên) — nếu không, tải lại trang là form lại trống.
const fillBody = grabFn('fillVietqrForm');
if (!/vietqrSettings/.test(fillBody)) {
  throw new Error('fillVietqrForm không đọc state.vietqrSettings — sau khi tải lại trang form vẫn trống');
}
console.log('E1 OK: renderAll điền form VietQR từ cài đặt đã lưu');
process.exit(0);
