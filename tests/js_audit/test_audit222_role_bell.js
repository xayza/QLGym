// Vòng 222: chuông PT lọc kind nợ/tồn kho cũ, vai trò lạ mặc định
// quyền thấp nhất, showPage chặn trang cấm theo vai trò.
const fs = require('fs');
const path = require('path');
const candidates = [
  path.resolve(__dirname, '../../app/static/app.js'),
  path.resolve(__dirname, '../qlgym-app/app/static/app.js'),
];
const src = fs.readFileSync(candidates.find((p) => fs.existsSync(p)), 'utf8');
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

const els = {};
function makeEl() {
  const classes = new Set(['hidden']);
  return {
    innerHTML: '', textContent: '', dataset: {},
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => { if (force) classes.add(c); else classes.delete(c); },
    },
  };
}
global.document = {
  querySelector: (sel) => (els[sel] = els[sel] || makeEl()),
  querySelectorAll: () => [],
};
eval([
  'const nonnegativeInt = (v) => Math.max(Math.trunc(Number(v) || 0), 0);',
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grabFn('cleanLegacyKey'),
  grabFn('canonicalRole'),
  grabFn('legacyId'),
  grab(/const asObjectList =[\s\S]*?;\n/),
  grab(/const pageMeta = \{[\s\S]*?\n\};/),
  grabFn('esc'),
  grabFn('renderBell'),
  grabFn('applyRoleVisibility'),
  grabFn('showPage'),
].join('\n') + `
  const $ = (selector) => document.querySelector(selector);
  const initials = () => 'PT';
  const renderActivePage = () => {};
  const state = { user: { role: 'trainer', username: 'pt' }, page: 'dashboard',
    notifications: [
      { kind: 'debt', title: 'A còn nợ 300.000đ', detail: 'Bấm để thu tiền', member_id: 1, page: 'payments' },
      { kind: 'STOCK', title: 'Nước sắp hết hàng', detail: 'Còn 1', member_id: null, page: 'pos' },
      { kind: 'expiring', title: 'A sắp hết hạn', detail: 'Gói · hết hạn', member_id: 1, page: 'members' },
    ] };
  globalThis.__state222 = state;
  globalThis.__renderBell222 = renderBell;
  globalThis.__applyRole222 = applyRoleVisibility;
  globalThis.__showPage222 = showPage;
`);

check('chuông PT không hiện nợ/tồn kho cũ', () => {
  globalThis.__renderBell222();
  const panel = els['#bellPanel'].innerHTML;
  if (panel.includes('còn nợ') || panel.includes('hết hàng')) {
    throw new Error('chuông PT còn mục tài chính: ' + panel);
  }
  if (!panel.includes('sắp hết hạn')) throw new Error('chuông PT mất mục hết hạn');
  if (els['#bellBadge'].textContent !== 1) {
    throw new Error('badge chuông PT sai: ' + els['#bellBadge'].textContent);
  }
});

check('chuông nhân viên vẫn đủ nợ/tồn kho', () => {
  globalThis.__state222.user = { role: 'staff', username: 'nv' };
  globalThis.__renderBell222();
  const panel = els['#bellPanel'].innerHTML;
  if (!panel.includes('còn nợ') || !panel.includes('hết hàng')) {
    throw new Error('chuông nhân viên bị lọc oan');
  }
});

check('vai trò lạ mặc định quyền thấp nhất', () => {
  const roleEls = [
    { dataset: { roleHide: 'trainer' }, classList: makeEl().classList },
    { dataset: { roleOnly: 'admin' }, classList: makeEl().classList },
  ];
  global.document.querySelectorAll = (sel) => (
    sel === '[data-role-only]' ? [roleEls[1]] : [roleEls[0]]);
  globalThis.__state222.user = { role: 'manager', username: 'x' };
  globalThis.__applyRole222();
  if (!roleEls[0].classList.contains('hidden')) {
    throw new Error('vai trò lạ vẫn thấy mục cấm PT');
  }
  if (!roleEls[1].classList.contains('hidden')) {
    throw new Error('vai trò lạ thấy mục admin');
  }
  global.document.querySelectorAll = () => [];
});

check('showPage chặn trang cấm theo vai trò', () => {
  for (const [role, page] of [['trainer', 'payments'], ['trainer', 'pos'],
      ['trainer', 'reports'], ['trainer', 'users'], ['staff', 'users'],
      ['manager', 'payments']]) {
    globalThis.__state222.user = { role, username: 'x' };
    globalThis.__state222.page = 'dashboard';
    globalThis.__showPage222(page);
    if (globalThis.__state222.page !== 'dashboard') {
      throw new Error(role + ' vào được trang ' + page);
    }
  }
  globalThis.__state222.user = { role: 'staff', username: 'nv' };
  globalThis.__showPage222('payments');
  if (globalThis.__state222.page !== 'payments') {
    throw new Error('nhân viên bị chặn trang thanh toán oan');
  }
  globalThis.__state222.user = { role: 'admin', username: 'ad' };
  globalThis.__showPage222('users');
  if (globalThis.__state222.page !== 'users') {
    throw new Error('admin bị chặn trang tài khoản oan');
  }
});

if (failures.length) { console.error('FAIL\n' + failures.join('\n')); process.exit(1); }
console.log('OK');
