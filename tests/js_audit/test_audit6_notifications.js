// Audit 6: openNotification — mỗi loại chuông phải mở đúng chỗ.
// Trích hàm thật từ app/static/app.js, stub $ / openMemberDetail / showPage.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fnSrc = src.match(/function openNotification\(memberId, page\) \{[\s\S]*?\n\}/)[0];

const calls = [];
global.$ = () => ({ classList: { add: () => {}, remove: () => {}, toggle: () => {} } });
global.openMemberDetail = (id) => calls.push(['profile', id]);
global.showPage = (page) => calls.push(['page', page]);
eval(fnSrc);

const cases = [
  // [loại chuông, member_id, page, kỳ vọng]
  ['expiring', 7, 'members', ['profile', 7]],
  ['sessions', 8, 'members', ['profile', 8]],
  ['debt', 9, 'payments', ['profile', 9]], // có member_id -> mở hồ sơ (chấp nhận theo vòng 5)
  ['trial', 10, 'members', ['profile', 10]],
  ['stock', 0, 'pos', ['page', 'pos']],
  ['face', 0, 'checkins', ['page', 'checkins']],
];
let failed = 0;
for (const [kind, memberId, page, want] of cases) {
  calls.length = 0;
  openNotification(memberId, page);
  const got = calls[0];
  const ok = got && got[0] === want[0] && got[1] === want[1];
  console.log(`${ok ? 'OK' : 'FAIL'}: chuông ${kind} -> ${JSON.stringify(got)}, kỳ vọng ${JSON.stringify(want)}`);
  if (!ok) failed++;
}
if (failed) { console.error(`${failed} case(s) FAILED`); process.exit(1); }
console.log('Audit6 notifications OK: cả 6 loại chuông đều mở đúng chỗ');
