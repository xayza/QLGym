// Vòng 263 — phân quyền: PT không thấy nút tạo PT/lịch PT/lớp học
// (backend chỉ cho PT điểm danh, bấm vào mới bị chặn).
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
for (const id of ['newTrainerBtn', 'newPtSessionBtn', 'newClassBtn']) {
  check(`${id} hidden for trainer`,
    new RegExp(`id="${id}"[^>]*data-role-hide="trainer"`).test(html), true);
}
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit263 trainer pt buttons');
