// Vòng 211: tài khoản VietQR thập phân/nhóm phẩy/dấu ngăn Ả Rập ở form
// lệch server (123456.00 thành 12345600 lưu sai tài khoản, 123,456 giữ
// phẩy bị server từ chối, 123456.50 thành tài khoản khác); kind xuất/
// trạng thái chèn dấu tổ hợp (che\u0301ckins/act\u0301ive) lệch server;
// legacyBool "bật" đọc thành tắt.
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
  /function legacyId\(value\) \{[^?\n]+\}/,
  /function vietqrAccountText\(value\) \{[\s\S]*?\n\}/,
  /const asObjectList = [^\n]+/,
  /function localDateText\(d\) \{[\s\S]*?\n\}/,
];
(async () => {
  await check('vietqrAccountText khớp server', async () => {
    eval(HELPERS.map(grab).join('\n'));
    const cases = [
      ['123456.0', '123456'], ['123456.00', '123456'],
      ['123456.000', '123456'], ['123456,00', '123456'],
      ['123,456', '123456'], ['1.234.567,00', '1234567'],
      ['1234.5678', '12345678'], ['123456٫00', '123456'],
      ['١٢٣٬٤٥٦', '123456'], ['123_456', '123456'],
      // Thập phân lẻ thật giữ nguyên để server từ chối, không đoán
      // thành tài khoản khác.
      ['123456.50', '123456.50'], ['123.45', '123.45'],
    ];
    for (const [input, expected] of cases) {
      const got = vietqrAccountText(input);
      if (got !== expected) throw new Error(`${input} -> ${got}, kỳ vọng ${expected}`);
    }
  });

  await check('exportCsv kind dấu tổ hợp', async () => {
    const state = { token: 'tok' };
    let fetched = '';
    global.fetch = async (url) => { fetched = url; return { ok: true, blob: async () => ({}) }; };
    global.document = { createElement: () => ({ click() {} }) };
    global.URL = { createObjectURL: () => 'blob:x', revokeObjectURL() {} };
    async function runActionOnce(_key, fn) { return fn(); }
    function toast() {}
    eval([...HELPERS.map(grab),
      grab(/async function exportCsv\(kind\) \{[\s\S]*?\n\}/)].join('\n'));
    await exportCsv('che\u0301ckins');
    if (!fetched.includes('kind=checkins')) throw new Error(`kind dấu tổ hợp: ${fetched}`);
    await exportCsv('me\u0301mbers');
    if (!fetched.includes('kind=members')) throw new Error(`kind dấu tổ hợp: ${fetched}`);
  });

  await check('cleanLegacyKey/legacyBool biến thể', async () => {
    eval(HELPERS.map(grab).join('\n'));
    if (cleanLegacyKey('act\u0301ive') !== 'active') throw new Error(`act tổ hợp: ${cleanLegacyKey('act\u0301ive')}`);
    if (cleanLegacyKey('che\u0301ckins') !== 'checkins') throw new Error(`checkins tổ hợp: ${cleanLegacyKey('che\u0301ckins')}`);
    if (cleanLegacyKey('cance\u0301lled') !== 'cancelled') throw new Error(`cancelled tổ hợp: ${cleanLegacyKey('cance\u0301lled')}`);
    for (const v of ['bật', 'BẬT', 'bat', 'mở', 'mo']) {
      if (!legacyBool(v)) throw new Error(`legacyBool ${v} thành tắt`);
    }
    for (const v of ['tắt', 'tat', 'false', 'off', '0']) {
      if (legacyBool(v)) throw new Error(`legacyBool ${v} thành bật`);
    }
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit211 search/csv/settings JS OK');
})();
