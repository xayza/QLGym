// Vòng 9 E6: mã JS chết sau khi gỡ PT/lớp khỏi giao diện và sau khi bỏ mục
// "Cần xử lý" — các hàm này không còn ai gọi, phải xóa hẳn để khỏi nhầm.
// (fillVietqrForm không nằm trong danh sách này: nó phải được GỌI, xem
// test_audit9_vietqr_form.js.)
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const dead = [
  'renderActionList', 'previewAvatar', 'renderPt', 'renderClasses',
  'deleteTrainer', 'updatePtSession', 'bookClassPrompt', 'viewClassBookings',
  'cancelClassBooking', 'newTrainer', 'newPtSession', 'newClass',
];
const stillThere = dead.filter((name) => new RegExp(`\\b${name}\\b`).test(src));
if (stillThere.length) {
  throw new Error('mã chết còn sót: ' + stillThere.join(', '));
}
console.log('E6 OK: đã xóa hết mã JS chết (PT/lớp/Cần xử lý/ảnh đại diện)');
process.exit(0);
