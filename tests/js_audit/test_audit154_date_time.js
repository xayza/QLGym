// Vòng 154 — ngày tên tháng + giờ compact/24:00, 24:00 kèm lẻ giây,
// tên tháng đầy đủ + lẻ giây + AM/PM, offset giờ 1 chữ số kèm phút
// (+7:30) hiện đúng giờ địa phương; offset rác giữ nguyên văn.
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

check('month name compact time', legacyDateTimeText('09 Dec 2026 100000'), '2026-12-09 10:00:00');
check('month name midnight', legacyDateTimeText('09 Dec 2026 24:00'), '2026-12-10 00:00:00');
check('midnight fraction', legacyDateTimeText('2026-12-09 24:00:00.500'), '2026-12-10 00:00:00');
check('full month fraction ampm', legacyDateTimeText('09 December 2026 10:00:00.123456 PM'), '2026-12-09 22:00:00');
check('full month comma fraction ampm', legacyDateTimeText('December 09, 2026 10:00:00.123456 PM'), '2026-12-09 22:00:00');
check('utc plus single digit offset', legacyDateTimeText('2026-12-09 10:00:00 UTC+7:30'), localText(new Date(Date.UTC(2026, 11, 9, 2, 30, 0))));
check('bare single digit offset', legacyDateTimeText('2026-12-09 10:00:00+7:30'), localText(new Date(Date.UTC(2026, 11, 9, 2, 30, 0))));
check('single digit negative offset', legacyDateTimeText('2026-12-09 10:00:00 UTC-5:30'), localText(new Date(Date.UTC(2026, 11, 9, 15, 30, 0))));
check('single digit offset seconds', legacyDateTimeText('2026-12-09 10:00:00+7:30:15'), localText(new Date(Date.UTC(2026, 11, 9, 2, 29, 45))));
check('invalid single digit offset minute', legacyDateTimeText('2026-12-09 10:00:00 UTC+7:99'), '2026-12-09 10:00:00 UTC+7:99');
check('invalid single digit offset hour', legacyDateTimeText('2026-12-09 10:00:00 UTC+24:30'), '2026-12-09 10:00:00 UTC+24:30');
check('date with single digit offset', legacyDateText('2026-12-09 10:00:00+7:30'), '2026-12-09');
// Vòng 184: ngày tường như server (_member_date_value chỉ trích ngày
// ghi trong chuỗi, "09 Dec 2026 24:00" là ngày 09/12 chứ không phải
// ngày địa phương của instant 10/12 00:00 như kỳ vọng cũ.
check('date with month name midnight', legacyDateText('09 Dec 2026 24:00'), '2026-12-09');

if (failed) process.exit(1);
console.log('audit154 date time OK');
