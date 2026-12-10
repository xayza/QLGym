// Vòng 7: bấm Đăng xuất phải hủy phiên thật trên server (POST /api/logout),
// không chỉ xóa token trong trình duyệt rồi để token cũ dùng tiếp được 24h.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grabFn(name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}
const apiCalls = [];
async function api(path, options = {}) { apiCalls.push({ path, method: options.method || 'GET' }); return {}; }
const state = { token: 'tokencu', user: { username: 'admin' }, pendingFaceMemberId: null, scanToastQueue: [], scanToastShowing: false, scanToastTimer: null };
let vietqrTimer = null;
let vietqrSeq = 0; let vietqrRefreshTimer = null;
let loadAllSeq = 0; let dashboardSeq = 0; let reportSeq = 0;
let memberDetailSeq = 0; let globalSearchSeq = 0; let bellSeq = 0;
let detailMember = null;
let globalSearchResults = []; let globalSearchQuery = ''; let globalSearchResultsQuery = '';
let cameraStream = null; let cameraGen = 0;
function closeModal() {}
function removeStored(key) { try { localStorage.removeItem(key); } catch {} }
const removed = [];
global.localStorage = { removeItem: (k) => removed.push(k) };
const hiddenToggles = [];
global.$ = () => ({ classList: { add: (c) => hiddenToggles.push(['add', c]), remove: (c) => hiddenToggles.push(['remove', c]) } });
eval(grabFn('logout'));
(async () => {
  await logout();
  await new Promise((r) => setTimeout(r, 50));
  if (!apiCalls.some((c) => c.path === '/api/logout' && c.method === 'POST')) {
    throw new Error('logout() không gọi POST /api/logout — token cũ vẫn dùng được sau khi đăng xuất');
  }
  if (state.token !== '' || !removed.includes('qlgym_token')) {
    throw new Error('logout() phải xóa token trong trình duyệt');
  }
  console.log('logout OK: đăng xuất hủy phiên trên server và xóa token local');
  process.exit(0);
})().catch((e) => { console.error('logout FAIL:', e.message); process.exit(1); });
