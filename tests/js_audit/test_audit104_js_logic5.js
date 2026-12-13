// Vòng 104: logic JS sâu lần năm — phiên cũ về muộn đá phiên mới,
// loadAll vỡ vì dòng sai dạng/API phụ lỗi, id + boolean đời cũ dạng chữ,
// hồ sơ về muộn ghi đè form đang mở.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
const money = (v) => `${Number(v || 0).toLocaleString('vi-VN')}đ`;

(async () => {
  await check('401 của phiên cũ không đăng xuất phiên mới, 401 cùng phiên vẫn đăng xuất', async () => {
    const state = { token: 'old' };
    let logouts = 0;
    function toast() {}
    function logout() { logouts++; state.token = ''; }
    global.fetch = async () => {
      state.token = 'new'; // đăng xuất + đăng nhập lại lúc request cũ đang bay
      return { ok: false, status: 401, json: async () => ({ error: 'Chưa đăng nhập' }) };
    };
    eval(grab(/async function api\(path, options = \{\}\) \{[\s\S]*?\n\}/));
    await api('/api/members').catch(() => {});
    if (logouts || state.token !== 'new') throw new Error('401 phiên cũ đá mất phiên mới');
    state.token = 'same';
    global.fetch = async () => ({ ok: false, status: 401, json: async () => ({ error: 'Chưa đăng nhập' }) });
    await api('/api/members').catch(() => {});
    if (logouts !== 1) throw new Error('401 cùng phiên không còn tự đăng xuất');
  });

  await check('poll + hẹn mở modal của phiên cũ không chạy trong phiên mới', async () => {
    const state = { token: 'old', lastFaceEventId: 5, pendingFaceMemberId: null, scanToastQueue: [], scanToastShowing: false };
    async function api() { state.token = 'new'; return [{ id: 6, member_id: 1, result: 'checkin' }]; }
    async function loadAll() {}
    function closeModal() {}
    function toast() {}
    function trimScanToastQueue() {}
    function showScanToast() { throw new Error('toast phiên cũ hiện trong phiên mới'); }
    eval(grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/));
    await pollFaceEventsOnce();
    if (state.lastFaceEventId !== 5 || state.scanToastQueue.length) {
      throw new Error(`poll phiên cũ nhảy mốc/xếp toast: last=${state.lastFaceEventId} queue=${state.scanToastQueue.length}`);
    }
    let modalSeq = 0;
    let ran = 0;
    global.$ = () => ({ classList: { contains: () => true } });
    state.token = 'old';
    eval(grab(/function scheduleAfterModal\(fn, delayMs = 350\) \{[\s\S]*?\n\}/));
    scheduleAfterModal(() => { ran++; }, 5);
    state.token = 'new';
    await new Promise((r) => setTimeout(r, 40));
    if (ran) throw new Error('hẹn mở modal phiên cũ chạy trong phiên mới');
  });

  await check('loadAll không vỡ vì dòng sai dạng + API phụ lỗi', async () => {
    const state = { user: { role: 'staff' }, lastFaceEventId: null, notifications: [], dahahiSettings: { domain: 'cu' }, deviceInfo: { webhook_urls: ['cu'] } };
    let loadAllSeq = 0;
    function canonicalRole(r) { return r; }
    global.$ = () => null;
    let rendered = 0;
    function renderAll() { rendered++; }
    async function loadReport() { return true; }
    async function api(path) {
      if (path === '/api/members') return [null, 'rac', { id: 1, full_name: 'Nam' }];
      if (path === '/api/plans') return [null, { id: 2 }];
      if (path === '/api/face-events') return [null, { id: 7 }];
      if (path === '/api/device-info' || path === '/api/settings/dahahi'
        || path === '/api/trainers' || path === '/api/pt-sessions' || path === '/api/classes') {
        throw new Error('API phụ lỗi');
      }
      return [];
    }
    eval([
      grab(/const asObjectList = [^\n]+/),
      grab(/async function loadAll\(scanOnly = false\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await loadAll();
    if (!rendered) throw new Error('loadAll không render');
    if (state.members.length !== 1 || state.plans.length !== 1 || state.faceEvents.length !== 1) {
      throw new Error(`dòng sai dạng còn trong state: members=${state.members.length} plans=${state.plans.length} face=${state.faceEvents.length}`);
    }
    if (state.lastFaceEventId !== 7) throw new Error(`mốc poll sai: ${state.lastFaceEventId}`);
    if (state.dahahiSettings?.domain !== 'cu' || state.deviceInfo?.webhook_urls?.[0] !== 'cu') {
      throw new Error('API phụ lỗi làm mất cài đặt/thông tin cũ');
    }
  });

  await check('id dạng chữ vẫn sửa/thu tiền/check-out được', () => {
    const state = {
      members: [{ id: '7', full_name: 'Nam', status: 'active', active_subscription: { id: '9' } }],
      plans: [{ id: '3', name: '6 tháng', is_active: 1 }],
      promotions: [{ id: '4', name: 'KM' }],
      products: [{ id: '5', name: 'Nước' }],
      invoices: [{ id: '11', member_id: '7', subscription_id: '9', debt_vnd: 100 }],
      subscriptions: [{ id: '9', member_id: '7', renewed_from_id: null }],
      checkins: [{ id: '13', member_id: '7', checkin_at: '2026-12-09 08:00:00' }],
    };
    let detailMember = null;
    const opened = [];
    function openModal(title) { opened.push(title); }
    function toast(msg) { throw new Error('toast lỗi: ' + msg); }
    function memberForm() { return ''; }
    function planForm() { return ''; }
    function promotionForm() { return ''; }
    function productForm() { return ''; }
    function togglePromotionFields() {}
    global.document = { querySelector: () => null };
    let checkedOut = null;
    function checkout(id) { checkedOut = id; }
    function newCheckin() { throw new Error('đang trong phòng mà check-in lại'); }
    function newSubscription() {}
    function openMemberDetail() {}
    function isInsideNow() { return true; }
    eval([
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function cleanLegacyNote\(value\) \{[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/const finiteNumber = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/),
      grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
      grab(/function legacyDateText[\s\S]*?\n\}/),
      grab(/function subscriptionStatus[\s\S]*?\n\}/),
      grab(/function planDisplayName[\s\S]*?\n\}/),
      grab(/function editMember\(id\) \{[^\n]+/),
      grab(/function editPlan\(id\) \{[^\n]+/),
      grab(/function editPromotion\(id\) \{[^\n]+/),
      grab(/function editProduct\(id\) \{[^\n]+/),
      grab(/function memberDebtInvoice\(memberId\) \{[\s\S]*?\n\}/),
      grab(/function subscriptionDebtInvoice\(subscriptionId\) \{[\s\S]*?\n\}/),
      grab(/function quickCheckinMember\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    editMember(7); editPlan(3); editPromotion(4); editProduct(5);
    if (opened.length !== 4) throw new Error(`chỉ mở được ${opened.length}/4 form sửa với id dạng chữ`);
    if (!memberDebtInvoice(7)) throw new Error('thu tiền theo hội viên không thấy nợ id dạng chữ');
    if (!subscriptionDebtInvoice(9)) throw new Error('thu tiền theo gói không thấy nợ id dạng chữ');
    quickCheckinMember(7);
    if (Number(checkedOut) !== 13) throw new Error('đang trong phòng (id dạng chữ) không check-out được');
  });

  await check('boolean đời cũ dạng chữ: gói/hội viên/DAHAHI hiện đúng', () => {
    const state = {
      plans: [
        { id: 1, name: 'Ngưng', price_vnd: 100, is_active: 'false' },
        { id: 2, name: 'Bán', price_vnd: 100, is_active: 'yes' },
        { id: 3, name: 'Bán2', price_vnd: 100, is_active: 2 },
      ],
      members: [],
      faceEvents: [],
      dahahiSettings: { domain: '', api_url: '', app_key: '', secret_set: 'false', device_code: '', poll_minutes: 10, enabled: 'false', version: 1 },
      deviceInfo: null,
    };
    function avatarHtml() { return ''; }
    function planOptionsStub() { return ''; }
    function memberOptions() { return ''; }
    function dedupeUnknownFaces() { return []; }
    const form = {
      dataset: {},
      elements: {
        domain: {}, api_url: {}, app_key: {}, secret_key: {}, device_code: {},
        poll_minutes: {}, enabled: {},
      },
    };
    global.$ = (sel) => (sel === '#dahahiForm' ? form : sel === '#dahahiStatus' ? {} : null);
    eval([
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function cleanLegacyNote\(value\) \{[\s\S]*?\n\}/),
      grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
      grab(/function userIsActive\(value\) \{[\s\S]*?\n\}/),
      grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/),
      grab(/function legacyDateText[\s\S]*?\n\}/),
      grab(/function subscriptionStatus[\s\S]*?\n\}/),
      grab(/function planDisplayName[\s\S]*?\n\}/),
      grab(/function planOptions\(selected = ''\) \{[^\n]+/),
      grab(/function memberForm\(member = \{\}, faceEvent = null\) \{[\s\S]*?\n\}/),
      grab(/function planForm\(plan = \{\}\) \{[\s\S]*?\n\}/),
      grab(/function renderKiosk\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    const options = planOptions();
    if (options.includes('Ngưng')) throw new Error('gói is_active=false (chữ) vẫn hiện trong dropdown bán');
    if (!options.includes('Bán') || !options.includes('Bán2')) throw new Error('gói is_active=yes/2 mất khỏi dropdown');
    if (planForm({ is_active: 'false' }).includes('checked')) throw new Error('form gói ngưng bán (chữ) vẫn tick Đang bán');
    if (!planForm({ is_active: 'yes' }).includes('checked')) throw new Error('form gói đang bán (yes) mất tick');
    if (memberForm({ id: 1, is_locked: 'false' }).includes('checked')) throw new Error('hội viên is_locked=false (chữ) hiện tick Tạm khóa, lưu là khóa oan');
    if (!memberForm({ id: 1, is_locked: 'yes' }).includes('checked')) throw new Error('hội viên is_locked=yes mất tick Tạm khóa');
    renderKiosk();
    if (form.elements.enabled.checked) throw new Error('DAHAHI enabled=false (chữ) hiện tick Bật, lưu là bật oan');
    if (!String(form.elements.secret_key.placeholder).includes('Nhập')) throw new Error('secret_set=false (chữ) báo đã lưu Secret Key');
  });

  await check('hồ sơ về muộn không ghi đè form mới + không mở trong phiên mới', async () => {
    const state = { token: 'old', user: { role: 'staff' }, modalSeq: 0 };
    let memberDetailSeq = 0;
    let detailMember = null;
    let modalSeq = 0;
    const statusText = { active: 'Đang tập' };
    const ICONS = { tag: '' };
    function badge(s) { return esc(s); }
    function avatarHtml() { return ''; }
    function memberRemaining() { return ''; }
    function isInsideNow() { return false; }
    function localDateText() { return '2026-12-09'; }
    function toast() {}
    let opened = 0;
    function openModal() { opened++; }
    global.document = { querySelector: () => ({ classList: { add() {} } }) };
    let mode = 'form';
    async function api() {
      if (mode === 'form') { modalSeq++; state.modalSeq++; } // người dùng mở form khác lúc hồ sơ đang tải
      else state.token = 'new'; // đăng nhập lại lúc hồ sơ đang tải
      return { member: { id: 1, full_name: 'Nam', status: 'active' }, subscriptions: [], invoices: [], checkins: [], payments: [], face_events: [], attendance: { dates: [] }, sales: [], measurements: [], open_checkin: null };
    }
    eval([
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/const finiteNumber = [^\n]+/),
      grab(/const asObjectList = [^\n]+/),
      grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await openMemberDetail(1);
    if (opened) throw new Error('hồ sơ về muộn ghi đè form đang mở');
    mode = 'session';
    await openMemberDetail(1);
    if (opened) throw new Error('hồ sơ phiên cũ mở trong phiên mới');
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit104 js logic 5');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
