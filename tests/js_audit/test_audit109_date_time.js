// Vòng 109 — ngày không tồn tại không lăn sang ngày khác ở trạng
// thái đang trong phòng/thời lượng tập; preview hết hạn chặn tháng/
// ngày tặng vượt trần server; năm dưới 1000 hiện đủ 4 số.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('missing ' + re);
  return m[0];
}
eval([
  grab(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
  grab(/function isInsideNow\(checkin\) \{[\s\S]*?\n\}/),
  grab(/function workoutDurationText\(inAt, outAt\) \{[\s\S]*?\n\}/),
  grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionEndDate\(startText, months, bonusDays = 0\) \{[\s\S]*?\n\}/),
].join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

check('invalid inside', isInsideNow({ checkin_at: '2026-02-30 10:00:00', checkout_at: null }), false);
check('invalid hour inside', isInsideNow({ checkin_at: '2026-12-09 99:00:00', checkout_at: null }), false);
check('valid inside', isInsideNow({ checkin_at: '2020-01-01 10:00:00', checkout_at: null }), true);
check('invalid duration', workoutDurationText('2026-02-30 10:00:00', '2026-03-02 11:30:00'), '—');
check('valid duration', workoutDurationText('2026-12-09 10:00:00', '2026-12-09 11:30:00'), '1 giờ 30 phút');
check('huge months', subscriptionEndDate('2026-12-09', 100000), '');
check('months over cap', subscriptionEndDate('2026-12-09', 601), '');
check('huge bonus', subscriptionEndDate('2026-12-09', 1, 100000), '');
check('bonus over cap', subscriptionEndDate('2026-12-09', 1, 4016), ''); // trần 3650 tặng KM + 365 tặng tay (vòng 232)
check('end beyond 9999', subscriptionEndDate('9999-12-01', 2), '');
check('valid preview', subscriptionEndDate('2026-12-09', 1, 7), '2027-01-15');
check('invalid local date', localDateText(new Date(NaN)), '');
check('utc year padded', fmtUtcToLocal('0999-01-05 00:00:00').slice(0, 4), '0999');

if (failed) process.exit(1);
console.log('audit109 date time OK');
