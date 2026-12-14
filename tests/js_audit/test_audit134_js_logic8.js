// Vòng 134: logic JS sâu lần tám — ảnh mặt Unicode bị JS loại,
// lưu VietQR khi chưa tải cài đặt xóa cấu hình, tối ưu DB/enterApp
// phiên cũ ghi đè/đá phiên mới, chọn hội viên/gói/lượt quét đã cũ
// lặng lẽ rơi sang người/gói/lượt khác.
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
  /function canonicalRole\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /const finiteNumber = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
];
const helpers = () => HELPERS.map(grab).join('\n');

(async () => {
  await check('ảnh mặt tên Unicode hiện được, đường nguy hiểm vẫn bị loại', () => {
    eval([helpers(),
      grab(/function safeAvatarPath\(value\) \{[\s\S]*?\n\}/),
      grab(/function faceEventImage\(event\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    if (safeAvatarPath('/faces/ảnh123.jpg') !== '/faces/ảnh123.jpg') {
      throw new Error('avatar Unicode bị loại: ' + JSON.stringify(safeAvatarPath('/faces/ảnh123.jpg')));
    }
    if (faceEventImage({ image_url: '/faces/ảnh123.jpg' }) !== '/faces/ảnh123.jpg') {
      throw new Error('ảnh lượt quét Unicode bị loại');
    }
    for (const bad of ['/faces/../secret.jpg', '/faces/a/b.jpg', 'javascript:alert(1)', 'data:image/svg+xml;base64,PHN2Zz4=']) {
      if (safeAvatarPath(bad) !== '') throw new Error('đường nguy hiểm lọt: ' + bad);
    }
  });

  await check('lưu VietQR khi chưa tải cài đặt không gửi form trắng xóa cấu hình', async () => {
    const state = { token: 't1', vietqrSettings: null, vietqr: null };
    let vietqrSaving = false;
    let apiCalls = 0;
    let toastText = '';
    function toast(text) { toastText = text; }
    function fillVietqrForm() {}
    async function api() { apiCalls++; return {}; }
    const field = () => ({ value: '', dataset: {} });
    const fields = { '#vietqrBank': field(), '#vietqrAccount': field(), '#vietqrName': field(), '#vietqrSepay': field() };
    global.$ = (sel) => fields[sel] || null;
    eval([helpers(), grab(/async function saveVietqr\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await saveVietqr();
    if (apiCalls !== 0) throw new Error('đã gửi form trắng lên server, xóa ngân hàng/tài khoản đã lưu');
    if (!toastText.includes('Làm mới')) throw new Error('không báo làm mới trước: ' + toastText);
  });

  await check('tối ưu DB xong sau đổi phiên không ghi đè/toast phiên mới', async () => {
    const state = { token: 'old', dbHealth: null };
    let toastText = '';
    let rendered = 0;
    function toast(text) { toastText = text; }
    function renderDbHealth() { rendered++; }
    async function api() {
      state.token = 'new';
      return { health: { db_size_kb: 12.5 }, backup_file: 'qlgym-test.db' };
    }
    global.$ = () => ({ disabled: false, textContent: '' });
    eval([helpers(), grab(/async function runOptimizeDb\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await runOptimizeDb();
    if (state.dbHealth !== null) throw new Error('dbHealth phiên cũ ghi vào phiên mới');
    if (toastText || rendered) throw new Error('toast/render phiên cũ hiện ở phiên mới');
  });

  await check('enterApp: loadAll phiên cũ lỗi không đá phiên mới', async () => {
    const state = { token: 'old', user: { username: 'a', full_name: 'A', role: 'staff' } };
    const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
    let logoutCalls = 0;
    let toastText = '';
    function toast(text) { toastText = text; }
    function logout() { logoutCalls++; }
    function applyRoleVisibility() {}
    function showPage() {}
    let rejectLoad;
    function loadAll() { return new Promise((_, reject) => { rejectLoad = reject; }); }
    const el = () => ({ classList: { add() {}, remove() {} }, textContent: '' });
    const els = { '#loginView': el(), '#appView': el(), '#userInfo': el() };
    global.$ = (sel) => els[sel] || null;
    eval([helpers(), grab(/function enterApp\(\) \{[\s\S]*?\n\}/)].join('\n'));
    enterApp();
    state.token = 'new';
    rejectLoad(new Error('Chưa đăng nhập'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    if (logoutCalls !== 0) throw new Error('phiên cũ đá phiên mới');
    if (toastText) throw new Error('toast lỗi phiên cũ hiện ở phiên mới: ' + toastText);
  });

  await check('hội viên/gói đã cũ không rơi sang người/gói đầu danh sách', () => {
    const state = {
      members: [{ id: 1, full_name: 'Người Một', code: 'HV1' }],
      plans: [{ id: 2, name: '1 tháng', price_vnd: 300000, is_active: 1 }],
      promotions: [],
    };
    let modalOpened = 0;
    let toastText = '';
    function toast(text) { toastText = text; }
    function openModal() { modalOpened++; }
    function memberOptions() { return '<option value="1">Người Một</option>'; }
    function planOptions() { return '<option value="2">1 tháng</option>'; }
    function promotionOptions() { return '<option value="">Không áp dụng</option>'; }
    function planIsActive() { return true; }
    function updateSubscriptionPreview() {}
    function localDateText() { return '2026-12-10'; }
    function newMember() {}
    function newPlan() {}
    function showPage() {}
    async function api() { return {}; }
    function scheduleAfterModal() {}
    function showScanToast() {}
    eval([helpers(),
      grab(/function newSubscription\(memberId = '', planId = '', promotionId = ''\) \{[\s\S]*?\n\}/),
      grab(/function newCheckin\(memberId = ''\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    newCheckin(999);
    if (modalOpened !== 0) throw new Error('check-in hội viên đã cũ mở form chọn người đầu tiên');
    newSubscription(999);
    if (modalOpened !== 0) throw new Error('đăng ký hội viên đã cũ mở form chọn người đầu tiên');
    newSubscription('', 999);
    if (modalOpened !== 0) throw new Error('đăng ký gói đã cũ mở form chọn gói đầu tiên');
    if (!toastText) throw new Error('không báo dữ liệu đã cũ');
  });

  await check('lượt mặt lạ đã cũ không gắn mã của lượt mới nhất khác người', () => {
    const state = {
      faceEvents: [{ id: 2, external_member_id: 'FACE-NEW', result: 'rejected' }],
      consumedFaceEvents: null,
    };
    let modalOpened = 0;
    let toastText = '';
    function toast(text) { toastText = text; }
    function openModal() { modalOpened++; }
    function latestUnknownFace() { return state.faceEvents[0]; }
    function faceEventImage() { return ''; }
    function memberForm() { return ''; }
    async function createMemberWithPlan() { return { id: 1 }; }
    async function api() { return {}; }
    function scheduleAfterModal() {}
    eval([helpers(), grab(/function newMemberFromFace\(eventId[^)]*\) \{[\s\S]*?\n\}/)].join('\n'));
    newMemberFromFace(999);
    if (modalOpened !== 0) throw new Error('lượt đã cũ mở form gắn mã lượt mới nhất của người khác');
    if (!toastText) throw new Error('không báo lượt quét đã cũ');
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit134_js_logic8');
})();
