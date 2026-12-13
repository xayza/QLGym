// Vòng 184 — hậu tố múi giờ tên kèm offset số / giây offset / khoảng
// trắng giữa tên múi với offset: "10 Dec 2026 10:00:00 GMT+7:30:15"
// và "GMT +7" hiện đúng giờ địa phương; ngày kèm giờ GMT+7/UT trần
// trích đúng ngày; offset rác giữ nguyên văn.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'legacyDateText', 'legacyDateTimeText'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
function localText(date) {
  const p = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())} ${p(date.getHours())}:${p(date.getMinutes())}:${p(date.getSeconds())}`;
}

check('gmt offset with seconds', legacyDateTimeText('10 Dec 2026 10:00:00 GMT+7:30:15'), localText(new Date(Date.UTC(2026, 11, 10, 2, 29, 45))));
check('utc offset with seconds', legacyDateTimeText('10 Dec 2026 10:00:00 UTC+7:30:15'), localText(new Date(Date.UTC(2026, 11, 10, 2, 29, 45))));
check('gmt space before offset', legacyDateTimeText('10 Dec 2026 10:00:00 GMT +7'), localText(new Date(Date.UTC(2026, 11, 10, 3, 0, 0))));
check('gmt offset minutes', legacyDateTimeText('10 Dec 2026 10:00:00 GMT+7:30'), localText(new Date(Date.UTC(2026, 11, 10, 2, 30, 0))));
check('date gmt offset', legacyDateText('10 Dec 2026 10:00 GMT+7'), '2026-12-10');
check('date bare ut', legacyDateText('10 Dec 2026 10:00 UT'), '2026-12-10');
check('date gmt offset minutes', legacyDateText('10 Dec 2026 10:00 GMT+7:30'), '2026-12-10');
check('gmt offset hours garbage stays', legacyDateTimeText('10 Dec 2026 10:00:00 GMT+24:00'), '10 Dec 2026 10:00:00 GMT+24:00');
check('gmt offset minutes garbage stays', legacyDateTimeText('10 Dec 2026 10:00:00 GMT+7:60'), '10 Dec 2026 10:00:00 GMT+7:60');
check('cut suffix stays', legacyDateTimeText('10 Dec 2026 10:00:00 CUT'), '2026-12-10 10:00:00 CUT');
check('date gmt offset garbage stays', legacyDateText('10 Dec 2026 10:00 GMT+24:00'), '2026-12-10 10:00 GMT+24:00');
check('date midnight wall date', legacyDateText('09 Dec 2026 24:00'), '2026-12-09');
check('date offset wall date', legacyDateText('2026-12-09 10:00:00+7:30'), '2026-12-09');

if (failed) process.exit(1);
console.log('audit184 date time OK');
