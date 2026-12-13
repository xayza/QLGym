// Vòng 148: toast tối ưu báo đã tạo bản sao lưu kể cả khi
// backup_file rỗng (sao lưu thất bại), admin tưởng đã có đường khôi phục.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }

const state = { dbHealth: null, token: 't' };
let toastText = '';
function toast(text) { toastText = text; }
function renderDbHealth() {}
async function api() {
  return { health: { db_size_kb: 12.5 }, backup_file: '' };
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

runOptimizeDb().then(() => {
  try {
    if (!toastText.includes('Đã tối ưu DB')) throw new Error('toast sai: ' + toastText);
    if (!toastText.includes('chưa tạo được bản sao lưu')) {
      throw new Error('không báo sao lưu thất bại: ' + toastText);
    }
  } catch (e) {
    failures.push(e.message);
  }
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit148_optimize_backup');
});
