// Vòng 199 — giờ 1 chữ số/chỉ-giờ, ngày thứ tự/tên tháng gạch nối,
// tên múi EST/JST, giờ Việt 10h30, a.m./p.m., tuần ISO hiện đúng như
// server; dạng mơ hồ BST/IST và giờ rác giữ nguyên văn.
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

check('single digit hour', legacyDateTimeText('2026-12-09 0:00:00'), '2026-12-09 00:00:00');
check('hour only', legacyDateTimeText('2026-12-09 22'), '2026-12-09 22:00:00');
check('hour only date', legacyDateText('2026-12-09 22'), '2026-12-09');
check('hour only z', legacyDateTimeText('2026-12-09 10Z'), localText(new Date(Date.UTC(2026, 11, 9, 10, 0, 0))));
check('compact offset short', legacyDateTimeText('20261209T100000+07'), localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('ordinal date', legacyDateText('9th Dec 2026'), '2026-12-09');
check('ordinal datetime', legacyDateTimeText('Dec 9th, 2026 10:00:00'), '2026-12-09 10:00:00');
check('hyphen month date', legacyDateText('09-Dec-2026'), '2026-12-09');
check('hyphen month datetime', legacyDateTimeText('09-Dec-2026 10:00:00'), '2026-12-09 10:00:00');
check('slash month datetime', legacyDateTimeText('09/Dec/2026 10:00:00'), '2026-12-09 10:00:00');
check('est zone', legacyDateTimeText('09 Dec 2026 10:00:00 EST'), localText(new Date(Date.UTC(2026, 11, 9, 15, 0, 0))));
check('jst zone', legacyDateTimeText('2026-12-09 10:00:00 JST'), localText(new Date(Date.UTC(2026, 11, 9, 1, 0, 0))));
check('est date', legacyDateText('09 Dec 2026 10:00 EST'), '2026-12-09');
check('bst ambiguous stays', legacyDateTimeText('09 Dec 2026 10:00:00 BST'), '2026-12-09 10:00:00 BST');
check('vietnamese h', legacyDateTimeText('2026-12-09 10h30'), '2026-12-09 10:30:00');
check('vietnamese h date', legacyDateText('2026-12-09 10h30'), '2026-12-09');
check('vietnamese h seconds', legacyDateTimeText('2026-12-09 10h30p15'), '2026-12-09 10:30:15');
check('pm dots', legacyDateTimeText('2026-12-09 10:00 p.m.'), '2026-12-09 22:00:00');
check('am dots', legacyDateTimeText('2026-12-09 10:00 a.m.'), '2026-12-09 10:00:00');
check('iso week date', legacyDateText('2026-W50-3'), '2026-12-09');
check('iso week datetime', legacyDateTimeText('2026-W50-3 10:00:00'), '2026-12-09 10:00:00');
check('h garbage stays', legacyDateTimeText('2026-12-09 25h00'), '2026-12-09 25h00');
check('hour garbage stays', legacyDateTimeText('2026-12-09 25'), '2026-12-09 25');

if (failed) process.exit(1);
console.log('audit199 date time OK');
