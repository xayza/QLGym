// Vòng 207: canonicalRole bỏ mọi dấu tổ hợp Mn/Me như server (không
// chỉ U+0300–U+036F), đăng xuất xóa DOM dữ liệu phiên cũ (thẻ doanh
// thu/chuông nợ/bảng/báo cáo/modal) cho người đăng nhập tiếp theo.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); console.log('OK: ' + name); }
  catch (e) { failures.push(`${name}: ${e.message}`); console.error('FAIL: ' + name + ' — ' + e.message); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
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

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
].join('\n'));

check('canonicalRole dấu tổ hợp ngoài U+0300–036F', () => {
  if (canonicalRole('tra\u20d0iner') !== 'trainer') throw new Error('U+20D0 không về trainer');
  if (canonicalRole('tra\u1ab0iner') !== 'trainer') throw new Error('U+1AB0 không về trainer');
  if (canonicalRole('trainer\u20dd') !== 'trainer') throw new Error('U+20DD không về trainer');
  if (canonicalRole('adm\ufe20in') !== 'admin') throw new Error('U+FE20 không về admin');
  if (canonicalRole('manager') !== '') throw new Error('vai trò lạ phải về rỗng');
});

// ---------- logout xóa DOM phiên cũ ----------
function makeEl() {
  const classes = new Set();
  return {
    innerHTML: 'SECRET207', textContent: 'SECRET207', value: 'SECRET207',
    dataset: {}, elements: { secret_key: { placeholder: '' } },
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c), toggle: () => {},
    },
    reset() { this.innerHTML = ''; },
  };
}
const els = {};
global.document = { querySelector: (sel) => (els[sel] = els[sel] || makeEl()) };
const logoutPieces = [
  grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
  grabFn('logout'),
].join('\n');
eval(logoutPieces + `
  const api = () => Promise.resolve({});
  const removeStored = () => {};
  const closeModal = () => {};
  let loadAllSeq = 0, dashboardSeq = 0, reportSeq = 0, memberDetailSeq = 0;
  let globalSearchSeq = 0, bellSeq = 0, cameraGen = 0, cameraStream = null;
  let detailMember = {}, globalSearchResults = [1], globalSearchQuery = 'x';
  let globalSearchResultsQuery = 'x', vietqrSeq = 0;
  let vietqrTimer = null, vietqrRefreshTimer = null;
  const state = { token: 'tok', user: { username: 'admin' }, scanToastTimer: null };
  globalThis.__logout207 = () => { logout(); return state; };
`);
check('logout xóa DOM dữ liệu phiên cũ', () => {
  const state = globalThis.__logout207();
  for (const sel of ['#statGrid', '#bellPanel', '#reportStats', '#usersTable',
    '#auditList', '#modalForm', '#paymentSummaryStrip', '#invoicesTable']) {
    if (els[sel].innerHTML !== '') throw new Error(sel + ' còn dữ liệu cũ: ' + els[sel].innerHTML);
  }
  if (els['#bellBadge'].textContent !== '') throw new Error('bellBadge còn số cũ');
  if (!els['#bellBadge'].classList.contains('hidden')) throw new Error('bellBadge chưa ẩn');
  if (state.token !== '' || state.user !== null) throw new Error('state chưa xóa phiên');
});

if (failures.length) { console.error('FAIL\n' + failures.join('\n')); process.exit(1); }
console.log('OK');
