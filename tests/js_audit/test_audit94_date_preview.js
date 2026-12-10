// Vòng 94: preview ngày hết hạn không tự lăn ngày không tồn tại
// (2026-02-30 thành tháng 3) và không tính với tháng/ngày tặng lẻ/rác.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const localDateTextSrc = src.match(/function localDateText\(d\) \{[\s\S]*?\n\}/)[0];
const fnSrc = src.match(/function subscriptionEndDate\([\s\S]*?\n\}/)[0];
eval(localDateTextSrc + "\n" + fnSrc);
let failed = 0;
function check(label, got, want) {
  if (got !== want) { console.error(`FAIL: ${label} = ${got}, want ${want}`); failed++; }
  else console.log(`OK: ${label} = ${got}`);
}
check('valid leap clamp', subscriptionEndDate('2028-02-29', 12, 0), '2029-02-27');
check('nonexistent day', subscriptionEndDate('2026-02-30', 1, 0), '');
check('garbage start', subscriptionEndDate('garbage', 1, 0), '');
check('fractional months', subscriptionEndDate('2026-01-15', 1.5, 0), '');
check('zero months', subscriptionEndDate('2026-01-15', 0, 0), '');
check('fractional bonus', subscriptionEndDate('2026-01-15', 1, 1.5), '');
check('year padded', localDateText(new Date(999, 0, 5)), '0999-01-05');
if (failed) process.exit(1);
console.log('audit94 date preview OK');
