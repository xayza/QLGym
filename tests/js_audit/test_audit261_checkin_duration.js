// Vòng 261 — điểm danh: bảng ra vào hiện thời lượng buổi tập /
// đã ở trong phòng bao lâu, không phải tự trừ giờ vào-ra.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
const fn = src.slice(src.indexOf('function renderCheckins'),
  src.indexOf('function initials'));
check('completed duration shown', fn.includes('workoutDurationText'), true);
check('inside elapsed shown', fn.includes('Đã ở'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit261 checkin duration');
