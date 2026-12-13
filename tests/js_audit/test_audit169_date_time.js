// Vòng 169 — ngày dạng Việt ("09 tháng 12 năm 2026"), tên tháng
// "Sept."/"Sept", vùng RFC 2822 "UT", chú thích cuối "(UTC)", ngày +
// giờ compact kèm AM/PM hiện đúng giờ địa phương; dạng rác giữ
// nguyên văn.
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

check('vietnamese date', legacyDateText('09 tháng 12 năm 2026'), '2026-12-09');
check('vietnamese date ngay prefix', legacyDateText('ngày 09 tháng 12 năm 2026'), '2026-12-09');
check('vietnamese date no diacritics', legacyDateText('09 thang 12 nam 2026'), '2026-12-09');
check('vietnamese date caps', legacyDateText('09 Tháng 12 Năm 2026'), '2026-12-09');
check('ngay prefix english month', legacyDateText('ngày 09 Dec 2026'), '2026-12-09');
check('sept dot date', legacyDateText('09 Sept. 2026'), '2026-09-09');
check('sept date', legacyDateText('09 Sept 2026'), '2026-09-09');
check('sept comma date', legacyDateText('Sept. 09, 2026'), '2026-09-09');
check('vietnamese date garbage stays', legacyDateText('32 tháng 12 năm 2026'), '2026-12-32');
check('vietnamese 2 digit year stays', legacyDateText('09 tháng 12 năm 26'), '09 tháng 12 năm 26');
check('vietnamese date with time', legacyDateText('09 tháng 12 năm 2026 10:00'), '2026-12-09');
check('vietnamese datetime', legacyDateTimeText('09 tháng 12 năm 2026 10:00:00'), '2026-12-09 10:00:00');
check('vietnamese datetime ngay prefix', legacyDateTimeText('ngày 09 tháng 12 năm 2026 10:00'), '2026-12-09 10:00:00');
check('vietnamese midnight', legacyDateTimeText('09 tháng 12 năm 2026 24:00'), '2026-12-10 00:00:00');
check('sept datetime', legacyDateTimeText('09 Sept. 2026 10:00:00'), '2026-09-09 10:00:00');
check('sept comma datetime', legacyDateTimeText('Sept. 09, 2026 10:00:00'), '2026-09-09 10:00:00');
check('rfc2822 ut zone', legacyDateTimeText('Wed, 09 Dec 2026 03:00:00 UT'), localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('ut zone wall', legacyDateTimeText('09 Dec 2026 10:00 UT'), localText(new Date(Date.UTC(2026, 11, 9, 10, 0, 0))));
check('rfc2822 trailing comment', legacyDateTimeText('Wed, 09 Dec 2026 03:00:00 +0000 (UTC)'), localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('comment with digits stays', legacyDateTimeText('2026-12-09 10:00:00 (GMT+7)'), '2026-12-09 10:00:00 (GMT+7)');
check('date compact ampm', legacyDateTimeText('2026-12-09 100000 PM'), '2026-12-09 22:00:00');
check('date compact am', legacyDateTimeText('2026-12-09 120000 AM'), '2026-12-09 00:00:00');
check('compact date ampm', legacyDateTimeText('20261209 100000 PM'), '2026-12-09 22:00:00');
check('date compact ampm garbage stays', legacyDateTimeText('2026-12-09 130000 PM'), '2026-12-09 130000 PM');
check('date text compact ampm', legacyDateText('2026-12-09 100000 PM'), '2026-12-09');

if (failed) process.exit(1);
console.log('audit169 date time OK');
