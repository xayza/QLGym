// Vòng 155 — ngày sinh dạng tên tháng ("15 Dec 2030", "December 15,
// 2030") từng giữ nguyên văn trong legacyDateText: ô date trong form
// sửa hội viên trống, lưu là xóa ngày sinh đã lưu (legacyDateTimeText
// đã đọc tên tháng, ô ngày chỉ nhận số nên form vẫn mất ngày).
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

check('day month year', legacyDateText('15 Dec 2030'), '2030-12-15');
check('full month comma', legacyDateText('December 15, 2030'), '2030-12-15');
check('full month no comma', legacyDateText('09 December 2026'), '2026-12-09');
check('month name with time', legacyDateText('15 Dec 2030 10:00:00'), '2030-12-15');
check('iso unchanged', legacyDateText('2026-12-09'), '2026-12-09');
check('dd/mm/yyyy unchanged', legacyDateText('09/12/2026'), '2026-12-09');
check('month only unchanged', legacyDateText('Dec 2030'), 'Dec 2030');
check('unknown month unchanged', legacyDateText('15 Foo 2030'), '15 Foo 2030');
check('invalid day not a real date', legacyDateText('32 Dec 2030'), '2030-12-32');

if (failed) process.exit(1);
console.log('audit155 member date OK');
