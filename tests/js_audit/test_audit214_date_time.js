// Vòng 214 — tên múi MSK/NPT/ACST, tiền tố thứ trong tuần, chú thích
// (UTC)/(MSK), giờ Việt lúc/giờ-phút hiện đúng như server; BST mơ hồ
// và chú thích có số (GMT+7) giữ nguyên văn.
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

check('msk zone', legacyDateTimeText('2026-12-09 10:00:00 MSK'), localText(new Date(Date.UTC(2026, 11, 9, 7, 0, 0))));
check('npt zone', legacyDateTimeText('2026-12-09 10:00:00 NPT'), localText(new Date(Date.UTC(2026, 11, 9, 4, 15, 0))));
check('acst zone', legacyDateTimeText('2026-12-09 10:00:00 ACST'), localText(new Date(Date.UTC(2026, 11, 9, 0, 30, 0))));
check('aedt zone', legacyDateTimeText('2026-12-09 10:00:00 AEDT'), localText(new Date(Date.UTC(2026, 11, 8, 23, 0, 0))));
check('msk date', legacyDateText('2026-12-09 10:00:00 MSK'), '2026-12-09');
check('weekday no comma', legacyDateTimeText('Wed 09 Dec 2026 10:00:00'), '2026-12-09 10:00:00');
check('weekday vn', legacyDateTimeText('Thứ Tư, 09/12/2026 10:00:00'), '2026-12-09 10:00:00');
check('weekday vn date', legacyDateText('Thứ Tư, 09/12/2026'), '2026-12-09');
check('weekday date only', legacyDateText('Wednesday, December 9, 2026'), '2026-12-09');
check('comment utc', legacyDateTimeText('2026-12-09 10:00:00 (UTC)'), '2026-12-09 10:00:00');
check('comment msk date', legacyDateText('2026-12-09 10:00:00 (MSK)'), '2026-12-09');
check('gio phut', legacyDateTimeText('2026-12-09 10 giờ 30 phút'), '2026-12-09 10:30:00');
check('luc', legacyDateTimeText('09/12/2026 lúc 10:30:00'), '2026-12-09 10:30:00');
check('h30p', legacyDateTimeText('2026-12-09 10h30p'), '2026-12-09 10:30:00');
check('bst ambiguous stays', legacyDateTimeText('2026-12-09 10:00:00 BST'), '2026-12-09 10:00:00 BST');
check('digit comment stays', legacyDateTimeText('2026-12-09 10:00:00 (GMT+7)'), '2026-12-09 10:00:00 (GMT+7)');

if (failed) process.exit(1);
console.log('audit214 date time OK');
