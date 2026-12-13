// Vòng 118: thông tin dữ liệu/sao lưu đời cũ phía giao diện — dung
// lượng thập phân bị cắt cụt, toàn vẹn/tên bản sao lưu toàn giác/vô
// hình hiện nguyên văn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }
function esc(s) { return String(s ?? ''); }
const state = {
  dbHealth: {
    integrity: ' ｏｋ\u200b ',
    db_size_kb: '１２,５',
    faces_count: '３',
    faces_size_kb: 4.5,
    backups_count: '２',
    latest_backup: 'ｑｌｇｙｍ-2026-12-10.db\u200b',
    counts: { members: '５', checkins: 7, invoices: 9 },
  },
};
let healthHtml = '';
const document = {
  querySelector: (sel) => (sel === '#dbHealthBox'
    ? { set innerHTML(v) { healthHtml = v; }, get innerHTML() { return healthHtml; } }
    : null),
};
const $ = (sel) => document.querySelector(sel);

eval([
  grabOpt(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/const legacyNumber = .*;/),
  grabOpt(/const nonnegativeInt = .*;/),
  grabOpt(/const finiteNumber = .*;/),
  grab(/function renderDbHealth\(\) \{[\s\S]*?\n\}/),
].join('\n'));

check('dung lượng thập phân + toàn vẹn/tên sao lưu canonical', () => {
  renderDbHealth();
  if (!healthHtml.includes('12,5 KB')) throw new Error('db_size_kb sai: ' + healthHtml);
  if (!healthHtml.includes('4,5 KB')) throw new Error('faces_size_kb sai: ' + healthHtml);
  if (!healthHtml.includes('<strong>OK</strong>')) throw new Error('integrity sai: ' + healthHtml);
  if (!healthHtml.includes('qlgym-2026-12-10.db')) throw new Error('latest_backup sai: ' + healthHtml);
  if (healthHtml.includes('\u200b')) throw new Error('còn ký tự vô hình: ' + healthHtml);
  if (!healthHtml.includes('5 HV')) throw new Error('counts sai: ' + healthHtml);
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit118_db_health');
