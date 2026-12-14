// Vòng 274 — điểm danh: cột gói hiện buổi còn lại/hạn gói của hội
// viên đang trong phòng để nhắc gia hạn ngay tại quầy.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function renderCheckins'),
  src.indexOf('function initials'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('helper', src.includes('function checkinPlanLeftText'), true);
check('shown', fn.includes('checkinPlanLeftText'), true);
check('sessions label', src.includes('buổi còn lại'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit274 checkin plan left');
