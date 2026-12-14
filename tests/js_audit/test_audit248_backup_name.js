// Vòng 248 — sao lưu: tên file tải về giữ timestamp server gửi
// (qlgym-backup-YYYYMMDD-HHMMSS.db), không rút thành ngày làm
// nhiều bản cùng ngày trùng tên.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
function asyncFn(name) {
  const i = src.indexOf(`async function ${name}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k += 1) {
    if (src[k] === '{') depth += 1;
    if (src[k] === '}') { depth -= 1; if (!depth) return src.slice(i, k + 1); }
  }
  throw new Error(name);
}
(async () => {
  const link = { click() {} };
  global.state = { token: 't' };
  global.runActionOnce = async (_k, f) => f();
  global.fetch = async () => ({
    ok: true,
    headers: { get: (h) => (h.toLowerCase() === 'content-disposition'
      ? 'attachment; filename="qlgym-backup-20261214-103045.db"' : null) },
    blob: async () => ({}),
  });
  global.document = { createElement: () => link };
  global.URL = { createObjectURL: () => 'blob:x', revokeObjectURL() {} };
  global.localDateText = () => '2026-12-14';
  global.toast = () => {};
  eval(asyncFn('downloadBackup'));
  await downloadBackup();
  check('backup filename keeps timestamp', link.download,
    'qlgym-backup-20261214-103045.db');
  if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
  console.log('OK audit248 backup name');
})();
