// Vòng 77: lưu cài đặt VietQR bấm đúp không gửi hai lượt (lượt sau báo
// lỗi version oan); đăng xuất giữa lúc lưu thì kết quả về sau không điền
// lại số tài khoản lên form đăng nhập.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  'let vietqrSaving = false;',
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function vietqrAccountText\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/async function saveVietqr\(\) \{[\s\S]*?\n\}/),
  grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/),
].join('\n');

const els = {
  '#vietqrBank': { value: 'MB', dataset: { version: '1' } },
  '#vietqrAccount': { value: '123456789', dataset: {} },
  '#vietqrName': { value: 'CLUB GYM', dataset: {} },
  '#vietqrSepay': { value: '', dataset: {} },
  '#vietqrConfigBadge': { textContent: '', className: '' },
};
global.$ = (sel) => els[sel] || null;
const state = { token: 'tok', vietqr: null, vietqrSettings: { bank: 'MB', account: '123456789', version: 1 } };
let apiCalls = 0;
let release;
async function api() {
  apiCalls++;
  await new Promise((r) => { release = r; });
  return { bank: 'MB', account: '123456789', account_name: 'CLUB GYM', version: 2, configured: true };
}
const toasts = [];
function toast(msg, err) { toasts.push([msg, err]); }
eval(pieces);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const first = saveVietqr();
  const second = saveVietqr();
  await sleep(20);
  if (apiCalls !== 1) throw new Error('bấm đúp lưu VietQR gửi ' + apiCalls + ' lượt');
  // Đăng xuất giữa lúc lưu: form bị xóa như logout() làm.
  state.token = '';
  els['#vietqrBank'].value = '';
  els['#vietqrAccount'].value = '';
  els['#vietqrName'].value = '';
  release();
  await Promise.all([first, second]);
  if (els['#vietqrAccount'].value) {
    throw new Error('lưu xong sau đăng xuất điền lại số tài khoản: ' + els['#vietqrAccount'].value);
  }
  if (toasts.some(([m]) => /Đã lưu thông tin VietQR/.test(m))) {
    throw new Error('lưu xong sau đăng xuất vẫn báo thành công trên màn đăng nhập');
  }
  console.log('audit77 OK: lưu VietQR một lượt, đăng xuất giữa chừng không điền lại form');
  process.exit(0);
})().catch((e) => { console.error('audit77 FAIL:', e.message); process.exit(1); });
