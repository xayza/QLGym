// Vòng 124 — giờ biến thể offset/compact/epoch/24:00/vô hình hiện
// đúng giờ địa phương, đuôi rác và AM/PM không hợp lệ không thành
// giờ thật.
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

check('invisible date', legacyDateText('2026\u200b-12-09'), '2026-12-09');
check('invisible datetime', legacyDateTimeText('2026-12-09\u200b 10:00:00'), '2026-12-09 10:00:00');
check('offset converted', legacyDateTimeText('2026-12-09T03:00:00Z'), localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('offset seconds', legacyDateTimeText('09/12/2026 10:00:00+07:00:30'), localText(new Date(Date.UTC(2026, 11, 9, 2, 59, 30))));
check('compact datetime', legacyDateTimeText('20261209220000'), '2026-12-09 22:00:00');
check('compact fractional', legacyDateTimeText('20261209 220000.5'), '2026-12-09 22:00:00');
check('compact date', legacyDateTimeText('20261209'), '2026-12-09 00:00:00');
check('midnight 24', legacyDateTimeText('09-12-2026 24:00:00'), '2026-12-10 00:00:00');
check('single digit minute', legacyDateTimeText('2026-12-09 10:5:00'), '2026-12-09 10:05:00');
const epochMs = Date.UTC(2026, 11, 9, 3, 0, 0);
check('epoch decimal seconds', legacyDateTimeText(`${epochMs / 1000}.0`), localText(new Date(epochMs)));
check('epoch microseconds', legacyDateTimeText(String(epochMs * 1000)), localText(new Date(epochMs)));
check('trailing junk', legacyDateTimeText('2026-12-09 10:00:00junk'), '2026-12-09 10:00:00junk');
check('invalid ampm hour', legacyDateTimeText('2026-12-09 13:00 PM'), '2026-12-09 13:00 PM');
check('invalid offset', legacyDateTimeText('2026-12-09T10:00:00+07:99'), '2026-12-09T10:00:00+07:99');

if (failed) process.exit(1);
console.log('audit124 date time OK');
