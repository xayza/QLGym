// Vòng 139 — compact ngày + giờ hai chấm/compact, tên tháng, hậu tố
// ICT/UTC và lẻ giây phẩy hiện đúng giờ địa phương; ngày kèm giờ
// thật trích đúng ngày, đuôi giờ rác giữ nguyên văn.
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

check('compact date colon time', legacyDateTimeText('20261209 10:00:00'), '2026-12-09 10:00:00');
check('compact date T colon', legacyDateTimeText('20261209T10:00:00'), '2026-12-09 10:00:00');
check('date compact time', legacyDateTimeText('2026-12-09 100000'), '2026-12-09 10:00:00');
check('date compact hhmm', legacyDateTimeText('09/12/2026 1000'), '2026-12-09 10:00:00');
check('month name', legacyDateTimeText('09 Dec 2026 10:00:00'), '2026-12-09 10:00:00');
check('month name ampm', legacyDateTimeText('Dec 09, 2026 10:00 PM'), '2026-12-09 22:00:00');
check('ict suffix', legacyDateTimeText('2026-12-09 10:00:00 ICT'), localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('utc suffix', legacyDateTimeText('2026-12-09 10:00:00 UTC'), localText(new Date(Date.UTC(2026, 11, 9, 10, 0, 0))));
check('utc plus suffix', legacyDateTimeText('2026-12-09 10:00:00 UTC+7'), localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('comma fraction slash', legacyDateTimeText('09/12/2026 10:00:00,5'), '2026-12-09 10:00:00');
check('invalid compact suffix', legacyDateTimeText('2026-12-09 999999'), '2026-12-09 999999');
check('date with valid time', legacyDateText('2026-12-09 10:00:00'), '2026-12-09');
check('date with compact time', legacyDateText('09/12/2026 100000'), '2026-12-09');
check('date invalid suffix', legacyDateText('2026-12-09 25:99:99'), '2026-12-09 25:99:99');

if (failed) process.exit(1);
console.log('audit139 date time OK');
