// Vòng 137: dán số tài khoản nhóm số vào form VietQR rồi lưu phải gửi
// số canonical như form điền lại, không bị server từ chối vì khoảng
// trắng/dấu chấm nhóm số.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const els = {
  '#vietqrBank': { value: 'MB', dataset: { version: '2' } },
  '#vietqrAccount': { value: '1234 5678.9012-34', dataset: {} },
  '#vietqrName': { value: 'CLUB GYM', dataset: {} },
  '#vietqrSepay': { value: '', dataset: {} },
};
global.$ = (sel) => els[sel] || null;
const state = { token: 't1', vietqrSettings: { bank: 'MB', account: '1' }, vietqr: null };
let sent = null;
async function api(path, opts) {
  sent = JSON.parse(opts.body);
  return { bank: sent.bank, account: sent.account, account_name: sent.account_name, version: 3 };
}
function toast() {}
function fillVietqrForm() {}
const pieces = [
  'let vietqrSaving = false;',
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function vietqrAccountText\(value\) \{[\s\S]*?\n\}/),
  grab(/async function saveVietqr\(\) \{[\s\S]*?\n\}/),
].join('\n');
eval(pieces);
(async () => {
  await saveVietqr();
  if (!sent || sent.account !== '12345678901234') {
    throw new Error('tài khoản gửi đi chưa canonical: ' + JSON.stringify(sent));
  }
  console.log('audit137 JS OK');
})().catch((e) => { console.error('audit137 JS FAIL:', e.message); process.exit(1); });
