// Vòng 44: logic giao diện JS sâu — loadAll/dashboard/hồ sơ race ghi đè
// dữ liệu mới bằng dữ liệu cũ, đổi hóa đơn thu tiền không đồng bộ số tiền,
// danh sách khuyến mại lệch gói đang chọn, gắn mặt chờ báo thành công giả,
// xóa/tải file lỗi mạng im lặng, localStorage hỏng làm sập đăng nhập/đăng
// xuất, phiên hết hạn không tự về màn đăng nhập, chuông XSS qua page.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId', 'invoiceStatus', 'invoiceDebt', 'paymentMethod'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const asObjectList = (value) => (Array.isArray(value) ? value.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : []);
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  // --- loadAll chồng nhau: lượt cũ về sau không ghi đè lượt mới ---
  await check('loadAll race', async () => {
    const state = { user: { role: 'staff' }, members: [], lastFaceEventId: 0, report: null };
    global.$ = () => ({ value: '' });
    let memberCalls = 0;
    async function api(path) {
      if (path.startsWith('/api/members')) { memberCalls++; if (memberCalls === 1) { await sleep(60); return [{ id: 'old' }]; } return [{ id: 'new' }]; }
      if (path === '/api/device-info' || path.startsWith('/api/settings') || path === '/api/reports') return {};
      return [];
    }
    function renderAll() {}
    async function loadReport() { return true; }
    let loadAllSeq = 0;
    eval([
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
      grab(/async function loadAll\(scanOnly = false\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await Promise.all([loadAll(), loadAll()]);
    if (state.members[0]?.id !== 'new') throw new Error('members bị ghi đè bởi lượt cũ: ' + JSON.stringify(state.members));
  });

  // --- renderDashboard chồng nhau: số cũ không ghi đè số mới ---
  await check('dashboard race', async () => {
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '' });
    const state = { user: { role: 'staff' }, checkins: [] };
    let calls = 0;
    const base = { total_members: 0, new_members_month: 0, inside_now: 0, checkins_today: 0, frozen_members: 0, expired_members: 0, expiring_soon: [], popular_plans: [], active_promotions: [], birthdays: [], trials: [], low_stock_products: [], revenue_today_vnd: 0, revenue_month_vnd: 0, revenue_year_vnd: 0 };
    async function api() { calls++; if (calls === 1) { await sleep(60); return { ...base, active_members: 111 }; } return { ...base, active_members: 222 }; }
    const money = (v) => `${v}đ`;
    const esc = (s) => String(s ?? '');
    const ICONS = new Proxy({}, { get: () => '' });
    function memberCellButton() { return ''; }
    function localDateText() { return '2026-01-01'; }
    function promotionBenefit() { return ''; }
    let dashboardSeq = 0;
    eval([grab(/const asObjectList = [^\n]+/), grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await Promise.all([renderDashboard(), renderDashboard()]);
    if (!els['#statGrid'].innerHTML.includes('222') || els['#statGrid'].innerHTML.includes('111')) {
      throw new Error('statGrid giữ số cũ: ' + els['#statGrid'].innerHTML.slice(0, 200));
    }
  });

  // --- Đổi hóa đơn thu tiền phải đồng bộ số tiền theo nợ hóa đơn mới ---
  await check('đổi hóa đơn đồng bộ số tiền', () => {
    const state = { invoices: [{ id: 1, debt_vnd: 300000 }, { id: 2, debt_vnd: 100000 }] };
    eval(grab(/function syncPaymentAmount\(select\) \{[\s\S]*?\n\}/));
    const amount = { value: '300.000' };
    syncPaymentAmount({ value: '2', form: { amount_vnd: amount } });
    if (amount.value.replace(/\D/g, '') !== '100000') throw new Error('amount=' + amount.value);
    const fn = grab(/function newPayment\(invoiceId = '', presetMethod = '', presetAmount = 0\) \{[\s\S]*?\n\}/);
    if (!fn.includes('syncPaymentAmount(this)')) throw new Error('select hóa đơn không gọi syncPaymentAmount');
  });

  // --- Danh sách khuyến mại khớp gói đang chọn + giữ khuyến mại chỉ định ---
  await check('khuyến mại khớp gói chọn', () => {
    const change = grab(/function changeSubscription\(id\) \{[^\n]+/);
    if (/promotionOptions\('', s\?\.member_id, s\?\.plan_id\)/.test(change)) throw new Error('đổi gói: khuyến mại tính theo gói cũ, không phải gói đang chọn');
    const renew = grab(/function renewSubscription\(id\) \{[^\n]+/);
    if (!/selectedPlanId/.test(renew)) throw new Error('gia hạn: gói cũ ngưng bán thì khuyến mại lệch gói đang chọn');
    const preview = grab(/function updateSubscriptionPreview\([^)]*\) \{[\s\S]*?\n\}/);
    if (!/keepPromotionId/.test(preview)) throw new Error('preview làm mới khuyến mại mất lựa chọn chỉ định');
    const sub = grab(/function newSubscription\(memberId = '', planId = '', promotionId = ''\) \{[\s\S]*?\n\}/);
    if (!/updateSubscriptionPreview\(true, promotionId\)/.test(sub)) throw new Error('đăng ký từ thẻ khuyến mại bị đổi sang ưu đãi khác');
  });

  // --- Gắn mặt chờ: API lỗi không báo thành công giả, đóng modal hủy chờ ---
  await check('gắn mặt chờ lỗi không báo thành công giả', async () => {
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: 9, scanToastQueue: [], scanToastShowing: false };
    async function api(path) {
      if (path.startsWith('/api/face-events')) return [{ id: 1, result: 'rejected', member_id: null, external_member_id: 'NEWFACE' }];
      if (path === '/api/members/9/face-code') throw new Error('Mã mặt đã gắn cho người khác');
      throw new Error('unexpected ' + path);
    }
    async function loadAll() {}
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    let closed = 0;
    function closeModal() { closed++; }
    function showScanToast() { state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    if (toasts.some(([m]) => m.includes('tự gắn mã'))) throw new Error('báo thành công giả: ' + JSON.stringify(toasts));
    if (state.pendingFaceMemberId !== 9) throw new Error('mất trạng thái chờ gắn mặt');
    if (closed) throw new Error('đóng modal dù gắn mặt thất bại');
    if (!toasts.some(([, err]) => err)) throw new Error('không báo lỗi gắn mặt');
  });
  await check('đóng modal hủy chờ gắn mặt', () => {
    const state = { pendingFaceMemberId: 9 };
    let modalSeq = 0; let vietqrSeq = 0; let vietqrRefreshTimer = null; let vietqrTimer = null;
    function stopEnrollCamera() {}
    global.document = { querySelector: () => ({ classList: { remove() {} } }) };
    global.$ = () => ({ classList: { add() {} } });
    eval(grab(/function closeModal\(\) \{[\s\S]*?\n\}/));
    closeModal();
    if (state.pendingFaceMemberId !== null) throw new Error('pending vẫn còn sau khi đóng modal');
  });

  // --- Hồ sơ hội viên: race + lỗi mạng báo toast, không sập ---
  await check('hồ sơ race + lỗi mạng', async () => {
    const state = { user: { role: 'staff' } };
    const detailOf = (id, name) => ({ member: { id, full_name: name, code: 'HV' + id, phone: '090', face_status: '', status: 'active', debt_vnd: 0, active_subscription: null }, invoices: [], payments: [], subscriptions: [], checkins: [], face_events: [], attendance: { total_days: 0, total_visits: 0, days_this_month: 0, visits_this_month: 0, current_streak_days: 0, dates: [] }, measurements: [], sales: [], open_checkin: null });
    async function api(path) {
      if (path === '/api/members/1/detail') { await sleep(60); return detailOf(1, 'NguoiCu'); }
      if (path === '/api/members/2/detail') return detailOf(2, 'NguoiMoi');
      throw new Error('mạng chập');
    }
    const cleanLegacyText = (s) => String(s ?? '').normalize('NFKC').trim();
    const legacyBool = (v) => v === true || v === 1 || v === 'true';
    const nonnegativeInt = (v) => Math.max(Math.trunc(Number(cleanLegacyText(v)) || 0), 0);
    const finiteNumber = (v) => Number(cleanLegacyText(v)) || 0;
    const asObjectList = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') : []);
    const esc = (s) => String(s ?? '');
    const money = (v) => `${v}đ`;
    const ICONS = { tag: '', alert: '' };
    const statusText = { active: 'Đang tập' };
    function badge(s) { return s; }
    function avatarHtml() { return ''; }
    function memberRemaining() { return ''; }
    function localDateText() { return '2026-01-01'; }
    const opened = [];
    function openModal(title, fields) { opened.push(fields); }
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    global.document = { querySelector: () => ({ classList: { add() {} } }) };
    let memberDetailSeq = 0;
    let detailMember = null;
    eval(grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/));
    await Promise.all([openMemberDetail(1), openMemberDetail(2)]);
    const last = opened[opened.length - 1] || '';
    if (!last.includes('NguoiMoi') || last.includes('NguoiCu')) throw new Error('hồ sơ cũ ghi đè hồ sơ mới');
    await openMemberDetail(3);
    if (!toasts.some(([, err]) => err)) throw new Error('lỗi mạng mở hồ sơ không báo toast');
  });

  // --- Sửa hội viên khi bị lọc khỏi danh sách + đăng ký mặt thiếu dữ liệu ---
  await check('sửa/đăng ký mặt khi hội viên không còn trong danh sách lọc', () => {
    const state = { members: [], pendingFaceMemberId: null };
    let detailMember = { id: 5, full_name: 'Anh Nam', avatar_path: '' };
    function memberForm(m = {}) { return m.full_name || ''; }
    const opened = [];
    function openModal(title, fields) { opened.push(fields); }
    async function api() { return {}; }
    const esc = (s) => String(s ?? '');
    function avatarHtml() { return ''; }
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    eval([
      grab(/function showFaceEnroll\(member\) \{[\s\S]*?\n\}/),
      grab(/function editMember\(id\) \{[^\n]+/),
    ].join('\n'));
    editMember(5);
    if (!opened[0]?.includes('Anh Nam')) throw new Error('form sửa trống khi hội viên bị lọc khỏi danh sách: ' + opened[0]);
    showFaceEnroll(undefined);
    if (!toasts.some(([, err]) => err)) throw new Error('showFaceEnroll(undefined) không báo lỗi thân thiện');
  });

  // --- Xóa/tải file lỗi mạng phải báo toast, không im lặng sập ---
  await check('xóa/tải file lỗi mạng báo toast', async () => {
    global.confirm = () => true;
    async function api() { throw new Error('mạng chập'); }
    async function loadAll() {}
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    const state = { token: 't', members: [{ id: 1 }], plans: [{ id: 1 }], promotions: [{ id: 1 }], products: [{ id: 1 }], report: { expenses: [{ id: 1 }] } };
    global.fetch = async () => { throw new Error('mạng chập'); };
    function localDateText() { return '2026-01-01'; }
    eval([
      grab(/async function reloadAfterAction\(successMessage = ''\) \{[\s\S]*?\n\}/),
      grab(/async function deleteMember\(id\) \{[^\n]+/),
      grab(/async function deletePlan\(id\) \{[^\n]+/),
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/),
      grab(/async function deletePromotion\(id\) \{[^\n]+/),
      grab(/async function deleteProduct\(id\) \{[^\n]+/),
      grab(/async function deleteExpense\(id\) \{[^\n]+/),
      grab(/async function downloadBackup\(\) \{[\s\S]*?\n\}/),
      grab(/async function exportCsv\(kind\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await deleteMember(1); await deletePlan(1); await deletePromotion(1);
    await deleteProduct(1); await deleteExpense(1);
    await downloadBackup(); await exportCsv('members');
    const errs = toasts.filter(([, err]) => err).length;
    if (errs < 7) throw new Error(`chỉ ${errs}/7 thao tác báo lỗi`);
  });

  // --- localStorage hỏng + đăng xuất dọn timer/hàng đợi ---
  await check('localStorage hỏng không sập đăng xuất', () => {
    global.localStorage = {
      getItem: () => { throw new Error('blocked'); },
      setItem: () => { throw new Error('blocked'); },
      removeItem: () => { throw new Error('blocked'); },
    };
    eval([
      grab(/function storedText\(key\) \{[^\n]+/),
      grab(/function storeText\(key, value\) \{[^\n]+/),
      grab(/function removeStored\(key\) \{[^\n]+/),
    ].join('\n'));
    storeText('k', 'v'); removeStored('k');
    if (storedText('k') !== '') throw new Error('storedText phải trả rỗng khi localStorage hỏng');
    const state = { token: 'tok', user: { username: 'a' }, pendingFaceMemberId: 9, scanToastQueue: [{ id: 1 }], scanToastShowing: true, scanToastTimer: null };
    async function api() { return {}; }
    let vietqrTimer = setInterval(() => {}, 10000);
    let vietqrSeq = 0; let vietqrRefreshTimer = null;
    let loadAllSeq = 0; let dashboardSeq = 0; let reportSeq = 0;
    let memberDetailSeq = 0; let globalSearchSeq = 0; let bellSeq = 0;
    let detailMember = null;
    let globalSearchResults = []; let globalSearchQuery = ''; let globalSearchResultsQuery = '';
    let cameraStream = null; let cameraGen = 0;
    let modalClosed = 0;
    function closeModal() { modalClosed++; }
    const toggles = [];
    global.$ = () => ({ classList: { add: (c) => toggles.push(c), remove() {} } });
    eval(grab(/function logout\(\) \{[\s\S]*?\n\}/));
    logout();
    if (state.token !== '' || state.pendingFaceMemberId !== null || state.scanToastQueue.length !== 0) throw new Error('đăng xuất không dọn trạng thái quét mặt');
    if (vietqrTimer !== null) { clearInterval(vietqrTimer); throw new Error('đăng xuất không dừng timer QR'); }
    if (!modalClosed) throw new Error('đăng xuất không đóng modal/camera');
    if (!toggles.includes('hidden')) throw new Error('đăng xuất không ẩn app/toast');
  });

  // --- Phiên hết hạn: api 401 Chưa đăng nhập tự đăng xuất, 401 cấm quyền thì không ---
  await check('api phiên hết hạn tự đăng xuất', async () => {
    const state = { token: 'tok' };
    let logouts = 0;
    function logout() { logouts++; state.token = ''; }
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    let mode = 'expired';
    global.fetch = async () => ({ ok: false, status: 401, json: async () => ({ error: mode === 'expired' ? 'Chưa đăng nhập' : 'Chỉ quản trị viên mới có quyền này' }) });
    eval(grab(/async function api\(path, options = \{\}\) \{[\s\S]*?\n\}/));
    await api('/api/members').catch(() => {});
    if (logouts !== 1) throw new Error('phiên hết hạn không tự đăng xuất');
    state.token = 'tok'; mode = 'forbidden';
    await api('/api/users').catch(() => {});
    if (logouts !== 1) throw new Error('401 cấm quyền bị đăng xuất oan');
  });

  // --- Chuông: page/member_id lạ không chèn được script vào onclick ---
  await check('chuông chống XSS onclick', () => {
    const state = { notifications: [{ member_id: '1);evil();//', page: "x');evil();//", title: 'T', detail: 'D' }] };
    const pageMeta = { dashboard: ['Tổng quan', ''], members: ['Hội viên', ''] };
    const els = { '#bellBadge': { textContent: '', classList: { toggle() {} } }, '#bellPanel': { innerHTML: '' } };
    global.$ = (sel) => els[sel];
    eval([
      grab(/function esc\(value\) \{[\s\S]*?\n\}/),
      grab(/const asObjectList = [^\n]+/),
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/function renderBell\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderBell();
    if (els['#bellPanel'].innerHTML.includes('evil')) throw new Error('onclick chuông chứa payload: ' + els['#bellPanel'].innerHTML);
  });

  // --- Đăng nhập bấm hai lần + đóng cửa/quét thử lỗi mạng có catch ---
  await check('đăng nhập/đóng cửa/quét thử có guard lỗi', () => {
    const login = src.slice(src.indexOf("$('#loginForm').addEventListener"), src.indexOf("$('#refreshBtn').addEventListener"));
    if (!/loginSaving|disabled/.test(login)) throw new Error('đăng nhập không chặn bấm hai lần');
    const close = src.slice(src.indexOf("$('#closeShopBtn').addEventListener"), src.indexOf("$('#quickMemberBtn')"));
    if (!/catch/.test(close)) throw new Error('đóng cửa lỗi mạng không báo toast');
    const sim = src.slice(src.indexOf("async function lanScan"), src.indexOf("$('#dahahiSyncBtn')"));
    if ((sim.match(/catch/g) || []).length < 3) throw new Error('nút LAN/cập nhật lỗi mạng không báo toast');
    if (src.includes('simulateScanBtn')) throw new Error('bản giao khách còn nút quét giả lập');
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit44 js logic');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
