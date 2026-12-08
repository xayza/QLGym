// B6: xem trước ngày hết hạn phải khớp cách tính của máy chủ (kẹp cuối tháng).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const localDateTextSrc = src.match(/function localDateText\(d\) \{[\s\S]*?\n\}/)[0];
const fnSrc = src.match(/function subscriptionEndDate\([\s\S]*?\n\}/)[0];
eval(localDateTextSrc + "\n" + fnSrc);
const cases = [
  ['2026-01-31', 1, 0, '2026-02-27'],
  ['2026-03-31', 1, 0, '2026-04-29'],
  ['2028-02-29', 12, 0, '2029-02-27'],
  ['2026-01-15', 6, 0, '2026-07-14'],
  ['2026-12-07', 1, 7, '2027-01-13'],
  ['2026-10-31', 3, 0, '2027-01-30'],
];
let failed = 0;
for (const [start, months, bonus, want] of cases) {
  const got = subscriptionEndDate(start, months, bonus);
  if (got !== want) { console.error(`FAIL: ${start} +${months}th +${bonus}d = ${got}, want ${want}`); failed++; }
  else console.log(`OK: ${start} +${months}th +${bonus}d = ${got}`);
}
if (failed) process.exit(1);
console.log('B6 OK: khớp máy chủ trên mọi ca biên');
