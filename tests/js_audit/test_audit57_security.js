// Vòng 57: PT không tải device-info (server chặn 401, loadAll không được
// sập theo), nhãn nhật ký đủ cho action audit mới.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  await check('nhãn nhật ký action mới', () => {
    const auditActionText = eval('(' + grab(/const auditActionText = \{[\s\S]*?\n\}/).replace('const auditActionText = ', '') + ')');
    for (const action of ['start_trial', 'set_face_code', 'add_measurement', 'delete_face_event',
      'create_class_session', 'book_class', 'cancel_class_booking', 'sync_dahahi',
      'import_dahahi', 'download_backup', 'shutdown']) {
      if (!auditActionText[action]) throw new Error('thiếu nhãn ' + action);
    }
  });
  await check('loadAll PT không gọi device-info', async () => {
    const state = { user: { role: 'trainer' }, members: [], checkins: [], lastFaceEventId: 0, notifications: [] };
    global.$ = () => ({ value: '', elements: { from: { value: '' }, to: { value: '' } } });
    const called = [];
    async function api(path) {
      called.push(path);
      if (path === '/api/device-info') throw new Error('PT không có quyền');
      if (path.startsWith('/api/settings')) return {};
      return [];
    }
    function renderAll() {}
    let loadAllSeq = 0;
    let reportSeq = 0;
    eval([
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
      grab(/async function loadReport\(from = '', to = ''\) \{[\s\S]*?\n\}/),
      grab(/async function loadAll\(scanOnly = false\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await loadAll();
    if (called.includes('/api/device-info')) throw new Error('PT vẫn gọi device-info');
  });
  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit57 JS OK');
})();
