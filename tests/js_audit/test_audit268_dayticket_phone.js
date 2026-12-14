// Vòng 268 — vé ngày: SĐT khách hôm nay và lead bấm gọi được như
// bảng hội viên, không phải chép tay số.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function renderDayTickets'),
  src.indexOf('async function saveDayTicketPrice'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('today phone plain', !fn.includes('href="tel:') && fn.includes('t.member_phone'), true);
check('lead phone tel', fn.includes('lead.phone'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit268 dayticket phone');
