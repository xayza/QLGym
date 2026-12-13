// Vòng 86: lưu cài đặt DAHAHI bấm đúp không gửi hai lượt (lượt sau báo
// lỗi version oan); đăng xuất giữa lúc lưu thì kết quả về sau không điền
// lại domain/app key lên màn đăng nhập.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  'let dahahiSaving = false;',
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = .*;/),
  grab(/const nonnegativeInt = .*;/),
  grab(/async function saveDahahi\(event\) \{[\s\S]*?\n\}/),
].join('\n');

const form = {
  dataset: { version: '1', dirty: '1' },
  elements: { enabled: { checked: true } },
  _data: {
    domain: 'example.com', api_url: '', app_key: 'appkey',
    secret_key: '', device_code: 'D1', poll_minutes: '10',
  },
};
global.FormData = class {
  constructor(f) { this.f = f; }
  entries() { return Object.entries(this.f._data); }
};
const state = { token: 'tok', dahahiSettings: { domain: 'example.com' } };
let apiCalls = 0;
let release;
async function api() {
  apiCalls++;
  await new Promise((r) => { release = r; });
  return { domain: 'example.com', app_key: 'appkey', version: 2 };
}
let renders = 0;
function renderKiosk() { renders++; }
const toasts = [];
function toast(msg, err) { toasts.push([msg, err]); }
eval(pieces);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const event = { preventDefault() {}, target: form };
  const first = saveDahahi(event);
  const second = saveDahahi(event);
  await sleep(20);
  if (apiCalls !== 1) throw new Error('bấm đúp lưu DAHAHI gửi ' + apiCalls + ' lượt');
  // Đăng xuất giữa lúc lưu.
  state.token = '';
  state.dahahiSettings = null;
  release();
  await Promise.all([first, second]);
  if (state.dahahiSettings) {
    throw new Error('lưu xong sau đăng xuất vẫn nạp lại cài đặt DAHAHI');
  }
  if (renders) throw new Error('lưu xong sau đăng xuất vẫn vẽ lại form DAHAHI');
  if (toasts.some(([m]) => /Đã lưu kết nối DAHAHI/.test(m))) {
    throw new Error('lưu xong sau đăng xuất vẫn báo thành công trên màn đăng nhập');
  }
  console.log('audit86 OK: lưu DAHAHI một lượt, đăng xuất giữa chừng không điền lại form');
  process.exit(0);
})().catch((e) => { console.error('audit86 FAIL:', e.message); process.exit(1); });
