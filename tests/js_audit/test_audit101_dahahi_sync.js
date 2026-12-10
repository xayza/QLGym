// Vòng 101: đồng bộ DAHAHI xong sau khi đăng xuất/đăng nhập phiên
// khác thì không toast/tải lại dữ liệu vào phiên mới.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = { token: 'tok1' };
const inFlightActions = new Set();
let handler = null;
function $(sel) {
  if (sel !== '#dahahiSyncBtn') return null;
  return { addEventListener: (event, fn) => { handler = fn; } };
}
let release;
async function api() {
  await new Promise((r) => { release = r; });
  return { status: 'Đã đồng bộ 1 lượt' };
}
let reloads = 0;
async function reloadAfterAction() { reloads++; }
const toasts = [];
function toast(msg, err) { toasts.push([msg, err]); }

eval([
  grab(/async function runActionOnce\(key, action\) \{[\s\S]*?\n\}/),
  grab(/\$\('#dahahiSyncBtn'\)\.addEventListener\('click', \(\) => runActionOnce\('dahahi-sync', async \(\) => \{[\s\S]*?\n\}\)\);/),
].join('\n'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  if (!handler) throw new Error('không gắn handler nút đồng bộ DAHAHI');
  const pending = handler();
  await sleep(20);
  // Đăng xuất rồi đăng nhập phiên khác giữa lúc đồng bộ.
  state.token = 'tok2';
  release();
  await pending;
  if (reloads) throw new Error('đồng bộ xong ở phiên cũ vẫn tải lại vào phiên mới');
  if (toasts.length) throw new Error('đồng bộ xong ở phiên cũ vẫn toast vào phiên mới: ' + JSON.stringify(toasts));
  console.log('audit101 OK: đồng bộ DAHAHI khóa theo token phiên');
  process.exit(0);
})().catch((e) => { console.error('audit101 FAIL:', e.message); process.exit(1); });
