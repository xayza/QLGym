// Vòng 123: xuất CSV hai loại khác nhau bấm liên tiếp không bị nuốt
// lượt thứ hai; bấm đúp cùng một loại vẫn chỉ xuất một lượt.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = { token: 'tok123' };
const fetched = [];
let releaseFetch = null;
global.fetch = (url) => {
  fetched.push(url);
  return new Promise((resolve) => {
    const done = () => resolve({ ok: true, blob: async () => ({}) });
    if (releaseFetch) releaseFetch.push(done); else releaseFetch = [done];
  });
};
global.document = { createElement: () => ({ click() {} }) };
global.URL = { createObjectURL: () => 'blob:x', revokeObjectURL() {} };
function toast() {}
const pieces = [
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
  'const inFlightActions = new Set();',
  grab(/async function runActionOnce\(key, action\) \{[\s\S]*?\n\}/),
  grab(/async function exportCsv\(kind\) \{[\s\S]*?\n\}/),
].join('\n');
eval(pieces);

(async () => {
  const first = exportCsv('members');
  const second = exportCsv('payments');
  const dup = exportCsv('members');
  await new Promise((resolve) => setTimeout(resolve, 20));
  if (fetched.length !== 2) {
    throw new Error('xuất 2 loại khác nhau chỉ gửi ' + fetched.length + ' lượt: ' + fetched.join(','));
  }
  if (!fetched.some((u) => u.includes('kind=members'))
      || !fetched.some((u) => u.includes('kind=payments'))) {
    throw new Error('thiếu loại xuất: ' + fetched.join(','));
  }
  (releaseFetch || []).forEach((done) => done());
  await Promise.all([first, second, dup]);
  console.log('audit123 JS OK');
  process.exit(0);
})().catch((e) => { console.error('audit123 JS FAIL:', e.message); process.exit(1); });
