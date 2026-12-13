// Vòng 229 — AM/PM dính liền, giờ chấm/offset chấm, hậu tố IANA/
// bracket fold, ngày ordinal ISO, giờ Việt rưỡi/kém/phút, ngày epoch
// hiện đúng như server; dạng rác giữ nguyên văn.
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

check('glued pm', legacyDateTimeText('2026-12-09 10:00PM'), '2026-12-09 22:00:00');
check('glued p.m', legacyDateTimeText('2026-12-09 10:00p.m'), '2026-12-09 22:00:00');
check('glued pm date', legacyDateText('2026-12-09 10:00p.m'), '2026-12-09');
check('dot time', legacyDateTimeText('09.12.2026 10.30.00'), '2026-12-09 10:30:00');
check('dot time iso', legacyDateTimeText('2026-12-09 10.30'), '2026-12-09 10:30:00');
check('dot offset', legacyDateTimeText('2026-12-09 10:00:00+07.00'),
  localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('dot offset date', legacyDateText('2026-12-09 10:00:00+07.00'), '2026-12-09');
check('iana suffix', legacyDateTimeText('2026-12-09 10:00:00 Asia/Bangkok'),
  localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('iana bracket', legacyDateTimeText('2026-12-09T10:00:00+07:00[Asia/Bangkok]'),
  localText(new Date(Date.UTC(2026, 11, 9, 3, 0, 0))));
check('iana fold edt', legacyDateTimeText('2026-11-01T01:30:00-04:00[America/New_York]'),
  localText(new Date(Date.UTC(2026, 10, 1, 5, 30, 0))));
check('iana fold est', legacyDateTimeText('2026-11-01T01:30:00-05:00[America/New_York]'),
  localText(new Date(Date.UTC(2026, 10, 1, 6, 30, 0))));
check('iana date', legacyDateText('2026-12-09 10:00:00 Asia/Bangkok'), '2026-12-09');
check('ordinal', legacyDateText('2026-343'), '2026-12-09');
check('ordinal basic', legacyDateText('2026343'), '2026-12-09');
check('ordinal time', legacyDateTimeText('2026-343 10:00:00'), '2026-12-09 10:00:00');
check('ordinal leap', legacyDateText('2024-366'), '2024-12-31');
check('ruoi', legacyDateTimeText('09/12/2026 10 giờ rưỡi'), '2026-12-09 10:30:00');
check('kem', legacyDateTimeText('09/12/2026 11 giờ kém 15'), '2026-12-09 10:45:00');
check('h30phut', legacyDateTimeText('09/12/2026 10h30phút'), '2026-12-09 10:30:00');
const epochNoon = Math.floor(new Date(2026, 11, 9, 12, 0, 0).getTime() / 1000);
check('epoch date', legacyDateText(String(epochNoon)), '2026-12-09');
check('epoch ms date', legacyDateText(String(epochNoon * 1000)), '2026-12-09');
check('iana garbage stays', legacyDateTimeText('2026-12-09 10:00:00 Asia/Foo'),
  '2026-12-09 10:00:00 Asia/Foo');
check('ordinal garbage stays', legacyDateText('2026-366'), '2026-366');
check('dot garbage stays', legacyDateTimeText('2026-12-09 10.99'), '2026-12-09 10.99');
check('kem garbage stays', legacyDateTimeText('09/12/2026 11 giờ kém 60'),
  '09/12/2026 11 giờ kém 60');

if (failed) process.exit(1);
console.log('audit229 date time OK');
