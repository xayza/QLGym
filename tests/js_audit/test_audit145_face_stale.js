// Vòng 145: xóa/gắn mặt lạ đã cũ (không còn trong danh sách) báo
// Làm mới, không hỏi xác nhận/gọi API; nguồn điểm danh dấu phân
// cách hiện là Quét mặt như server.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
async function check(name, fn) {
  try { await fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

check('mặt lạ đã cũ + nguồn dấu phân cách', async () => {
  const toasts = [];
  const apiCalls = [];
  let confirms = 0;
  const state = {
    token: 'token145',
    faceEvents: [{ id: 5, external_member_id: 'FACE145', result: 'rejected' }],
    members: [{ id: 1, full_name: 'A145', status: 'active' }],
    checkins: [],
  };
  const inFlightActions = new Set();
  function toast(message, isError) { toasts.push([message, isError]); }
  function confirm() { confirms += 1; return true; }
  async function api(path) { apiCalls.push(path); return {}; }
  async function reloadAfterAction() {}
  async function runActionOnce(key, action) { return action(); }
  function $(selector) {
    if (selector === '#unknownMember-5') return { value: '1' };
    return null;
  }
  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function faceCodeText\(value\) \{[\s\S]*?\n\}/), grab(/function faceCodeKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/).replace('const legacyNumber', 'var legacyNumber'),
    grab(/const nonnegativeInt = [^\n]+/).replace('const nonnegativeInt', 'var nonnegativeInt'),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grab(/function checkinSource\(checkin\) \{[\s\S]*?\n\}/),
    grab(/async function deleteFaceEvent\(eventId\) \{[\s\S]*?\n\}/),
    grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/),
  ].join('\n'));

  if (checkinSource({ source: 'face-scan' }) !== 'face') {
    throw new Error('nguồn face-scan không thành face');
  }
  if (checkinSource({ source: 'manual_entry' }) !== 'manual') {
    throw new Error('nguồn manual_entry không thành manual');
  }

  await deleteFaceEvent(99999);
  if (confirms) throw new Error('lượt quét đã cũ vẫn hỏi xác nhận xóa');
  if (apiCalls.length) throw new Error('lượt quét đã cũ vẫn gọi API xóa');
  if (!toasts.some(([m]) => String(m).includes('Làm mới'))) {
    throw new Error('xóa lượt đã cũ không báo Làm mới: ' + JSON.stringify(toasts));
  }

  await assignFaceCode(99999);
  if (apiCalls.length) throw new Error('gắn mặt đã cũ vẫn gọi API');
  if (toasts.filter(([m]) => String(m).includes('Làm mới')).length < 2) {
    throw new Error('gắn mặt đã cũ không báo Làm mới: ' + JSON.stringify(toasts));
  }

  // Lượt còn trong danh sách vẫn xóa/gắn như cũ.
  await deleteFaceEvent(5);
  if (!confirms || !apiCalls.includes('/api/face-events/5')) {
    throw new Error('lượt còn trong danh sách không xóa được');
  }
  await assignFaceCode(5);
  if (!apiCalls.includes('/api/members/1/face-code')) {
    throw new Error('lượt còn trong danh sách không gắn được');
  }
});

(async () => {
  await new Promise((resolve) => setTimeout(resolve, 50));
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit145_face_stale');
})();
