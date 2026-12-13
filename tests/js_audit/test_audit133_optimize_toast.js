// Vòng 133: toast tối ưu DB cắt cụt dung lượng thập phân (12,5 KB
// thành 12 KB) và tên bản sao lưu toàn giác/vô hình hiện nguyên văn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }

const state = { dbHealth: null };
let toastText = '';
function toast(text) { toastText = text; }
function renderDbHealth() {}
async function api() {
  return {
    health: { db_size_kb: '１２,５' },
    backup_file: 'ｑｌｇｙｍ-2026-12-10.db\u200b',
  };
}
const document = { querySelector: () => null };
const $ = () => ({ disabled: false, textContent: '' });

eval([
  grabOpt(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/const legacyNumber = .*;/),
  grabOpt(/const nonnegativeInt = .*;/),
  grabOpt(/const finiteNumber = .*;/),
  grab(/async function runOptimizeDb\(\) \{[\s\S]*?\n\}/),
].join('\n'));

check('toast dung lượng thập phân + tên sao lưu canonical', async () => {});
runOptimizeDb().then(() => {
  try {
    if (!toastText.includes('12,5 KB')) throw new Error('dung lượng sai: ' + toastText);
    if (!toastText.includes('qlgym-2026-12-10.db')) throw new Error('tên sao lưu sai: ' + toastText);
    if (toastText.includes('\u200b')) throw new Error('còn ký tự vô hình: ' + toastText);
  } catch (e) {
    failures.push(e.message);
  }
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit133_optimize_toast');
});
