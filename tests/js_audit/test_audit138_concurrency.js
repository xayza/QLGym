// Vòng 138: poll gắn mặt chờ thành công sau khi đổi phiên không được
// toast/đóng modal của phiên mới.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'legacyId'].map((n) => {
  const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  return m ? m[0] : '';
}).join('\n'));

const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('không tìm thấy: ' + re);
  return m[0];
}

(async () => {
  const state = {
    token: 'old-token',
    lastFaceEventId: 10,
    pendingFaceMemberId: 7,
    pendingFaceModalSeq: 1,
    modalSeq: 1,
    members: [],
    scanToastQueue: [],
    scanToastShowing: false,
  };
  const toasts = [];
  let closedModal = 0;
  let loaded = 0;
  async function api(path) {
    if (path.startsWith('/api/face-events?')) {
      return [{ id: 11, member_id: null, external_member_id: 'FACE138', result: 'rejected' }];
    }
    if (path.includes('/face-code')) {
      // Đăng xuất/đăng nhập lại + mở modal khác trong lúc gắn mặt.
      state.token = 'new-token';
      state.modalSeq = 2;
      return {};
    }
    return {};
  }
  function toast(message) { toasts.push(message); }
  function closeModal() { closedModal += 1; }
  async function loadAll() { loaded += 1; }
  function trimScanToastQueue() {}
  function showScanToast() {}
  function faceMemberExists() { return false; }
  function isKnownFaceCode() { return false; }
  eval(grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/));
  await pollFaceEventsOnce();
  check('gắn mặt phiên cũ không toast/đóng modal phiên mới', () => {
    if (toasts.length) throw new Error('toast phiên cũ: ' + JSON.stringify(toasts));
    if (closedModal) throw new Error('đã đóng modal phiên mới');
    if (loaded) throw new Error('vẫn loadAll theo phiên cũ');
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit138 concurrency');
})();
