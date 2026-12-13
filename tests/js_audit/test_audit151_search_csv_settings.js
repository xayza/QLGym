// Vòng 151: tìm kiếm toàn app trùng hội viên id biến thể không hiện
// hai lần; exportCsv kind dấu ngăn gửi loại chuẩn; form VietQR tài
// khoản chữ số Ả Rập/nhóm gạch dưới hiện và lưu dạng chuẩn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
  /function vietqrAccountText\(value\) \{[\s\S]*?\n\}/,
  /const asObjectList = [^\n]+/,
  /function localDateText\(d\) \{[\s\S]*?\n\}/,
];
const esc = (v) => String(v ?? '');

(async () => {
  await check('global search trùng hội viên', async () => {
    const box = { innerHTML: '', classList: { add() {}, remove() {} } };
    global.$ = () => box;
    global.esc = esc;
    global.memberCell = (name) => String(name || '');
    let globalSearchResults = [
      { id: 2, full_name: 'An' },
      { id: '２', full_name: 'An' },
      { id: 3, full_name: 'Binh' },
    ];
    let globalSearchQuery = 'an';
    eval([...HELPERS.map(grab),
      grab(/function renderGlobalSearchResults\(\) \{[\s\S]*?\n\}/)].join('\n'));
    renderGlobalSearchResults();
    const count = (box.innerHTML.match(/selectGlobalSearchMember\(2\)/g) || []).length;
    if (count !== 1 || !box.innerHTML.includes('selectGlobalSearchMember(3)')) {
      throw new Error(`trùng hội viên trong tìm kiếm toàn app: ${box.innerHTML}`);
    }
  });

  await check('exportCsv kind dấu ngăn', async () => {
    const state = { token: 'tok' };
    let fetched = '';
    global.fetch = async (url) => {
      fetched = url;
      return { ok: true, blob: async () => ({}) };
    };
    global.document = { createElement: () => ({ click() {} }) };
    global.URL = { createObjectURL: () => 'blob:x', revokeObjectURL() {} };
    async function runActionOnce(_key, fn) { return fn(); }
    function toast() {}
    eval([...HELPERS.map(grab),
      grab(/async function exportCsv\(kind\) \{[\s\S]*?\n\}/)].join('\n'));
    await exportCsv('check-ins');
    if (!fetched.includes('kind=checkins')) {
      throw new Error(`kind dấu ngăn gửi nguyên văn: ${fetched}`);
    }
  });

  await check('form VietQR tài khoản biến thể', async () => {
    const arabic = '١٢٣٤٥٦';
    const els = {
      '#vietqrBank': { value: '', dataset: {} },
      '#vietqrAccount': { value: '', dataset: {} },
      '#vietqrName': { value: '', dataset: {} },
      '#vietqrSepay': { value: '', dataset: {} },
      '#vietqrConfigBadge': { textContent: '', className: '' },
    };
    global.$ = (sel) => els[sel];
    const state = { token: 'tok', vietqrSettings: {
      bank: 'MB', account: arabic, account_name: 'NGUYEN VAN A',
      configured: true, version: 1,
    } };
    let payload = null;
    async function api(_url, opts) {
      payload = JSON.parse(opts.body);
      return { ...state.vietqrSettings, account: payload.account };
    }
    function toast() {}
    let vietqrSaving = false;
    eval([...HELPERS.map(grab),
      grab(/async function saveVietqr\(\) \{[\s\S]*?\n\}/),
      grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/)].join('\n'));
    fillVietqrForm();
    if (els['#vietqrAccount'].value !== '123456') {
      throw new Error(`tài khoản Ả Rập hiện nguyên văn: ${els['#vietqrAccount'].value}`);
    }
    els['#vietqrAccount'].value = '123_456';
    await saveVietqr();
    if (!payload || payload.account !== '123456') {
      throw new Error(`tài khoản gạch dưới lưu nguyên văn: ${JSON.stringify(payload)}`);
    }
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit151 search/csv/settings JS OK');
})();
