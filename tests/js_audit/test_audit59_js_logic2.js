// Vòng 59: logic giao diện JS sâu lần hai — đăng xuất còn dữ liệu/phiên cũ
// chạy ngầm hiện lại, modal đang lưu đóng rồi mở form khác lưu trùng,
// hẹn mở hồ sơ/QR/gắn mặt ghi đè form người dùng vừa mở, gắn mặt chờ đóng
// nhầm modal khác, QR trả đủ đóng nhầm modal mới, thao tác thành công mà
// tải lại lỗi bị báo như thất bại, toast quét tay ghi đè toast đang hiện.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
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
  // --- Đăng xuất: xóa dữ liệu người cũ, dừng camera quầy, vô hiệu lượt tải ngầm ---
  await check('đăng xuất xóa dữ liệu + dừng camera + hủy lượt tải ngầm', () => {
    const state = {
      token: 'tok', user: { username: 'admin' }, pendingFaceMemberId: 9,
      scanToastQueue: [{ id: 1 }], scanToastShowing: true, scanToastTimer: null,
      members: [{ id: 1 }], plans: [1], promotions: [1], subscriptions: [1],
      invoices: [1], payments: [1], checkins: [1], faceEvents: [1],
      trainers: [1], ptSessions: [1], classes: [1], products: [1], sales: [1],
      report: { revenue_vnd: 1 }, users: [1], auditLogs: [1], notifications: [1],
      deviceInfo: {}, dahahiSettings: {}, vietqrSettings: {}, dbHealth: {},
      memberSearchResults: [1], checkinSearchResults: [1], lastFaceEventId: 42,
    };
    async function api() { return {}; }
    let vietqrTimer = null; let vietqrSeq = 0; let vietqrRefreshTimer = null;
    let loadAllSeq = 0; let dashboardSeq = 0; let reportSeq = 0;
    let memberDetailSeq = 0; let globalSearchSeq = 0; let bellSeq = 0;
    let detailMember = { id: 1 };
    let globalSearchResults = [{ id: 1 }]; let globalSearchQuery = 'a'; let globalSearchResultsQuery = 'a';
    let cameraStopped = 0;
    let cameraStream = { getTracks: () => [{ stop: () => { cameraStopped++; } }] };
    let cameraGen = 0;
    function closeModal() {}
    function removeStored() {}
    global.$ = () => ({ classList: { add() {}, remove() {} } });
    eval(grab(/function logout\(\) \{[\s\S]*?\n\}/));
    logout();
    for (const key of ['members', 'plans', 'promotions', 'subscriptions', 'invoices', 'payments', 'checkins', 'faceEvents', 'trainers', 'ptSessions', 'classes', 'products', 'sales', 'users', 'auditLogs', 'notifications']) {
      if (state[key].length) throw new Error(`state.${key} còn dữ liệu người cũ sau đăng xuất`);
    }
    if (state.report || state.deviceInfo || state.dahahiSettings || state.vietqrSettings || state.dbHealth) {
      throw new Error('báo cáo/cài đặt người cũ còn trong state');
    }
    if (state.memberSearchResults || state.checkinSearchResults || state.lastFaceEventId !== null) {
      throw new Error('kết quả tìm kiếm/mốc quét mặt người cũ còn trong state');
    }
    if (!cameraStopped || cameraStream !== null) throw new Error('camera quầy không tắt khi đăng xuất');
    if (!loadAllSeq || !dashboardSeq || !reportSeq || !memberDetailSeq || !globalSearchSeq || !bellSeq) {
      throw new Error('lượt tải ngầm của phiên cũ không bị vô hiệu');
    }
    if (detailMember || globalSearchResults.length || globalSearchQuery) {
      throw new Error('hồ sơ/tìm kiếm toàn app của phiên cũ còn sót');
    }
  });

  // --- Poll quét mặt về sau khi đã đăng xuất: không hiện toast người cũ ---
  await check('poll quét mặt sau đăng xuất không hiện toast', async () => {
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: null, scanToastQueue: [], scanToastShowing: false };
    async function api(path) {
      if (path.startsWith('/api/face-events')) {
        state.token = ''; // đăng xuất trong lúc poll đang chờ mạng
        return [{ id: 1, result: 'checkin', member_id: 5, external_member_id: 'HV0005' }];
      }
      throw new Error('unexpected ' + path);
    }
    let loadAllCalls = 0;
    async function loadAll() { loadAllCalls++; }
    function toast() {}
    function closeModal() {}
    let shown = 0;
    function showScanToast() { shown++; state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    if (shown || state.scanToastQueue.length || loadAllCalls) {
      throw new Error(`toast/tải dữ liệu sau đăng xuất: shown=${shown} queue=${state.scanToastQueue.length} loadAll=${loadAllCalls}`);
    }
  });

  // --- Chuông làm mới ngầm: lượt cũ/đã đăng xuất không ghi đè chuông mới ---
  await check('chuông ngầm không ghi đè sau đăng xuất/lượt mới', async () => {
    const state = { token: 't', notifications: [{ title: 'cu' }] };
    let calls = 0;
    async function api() {
      calls++;
      if (calls === 1) { await sleep(50); return [{ title: 'rat-cu' }]; }
      return [{ title: 'moi' }];
    }
    let rendered = 0;
    function renderBell() { rendered++; }
    let bellSeq = 0;
    eval([grab(/const asObjectList = [^\n]+/), grab(/async function refreshNotifications\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await Promise.all([refreshNotifications(), refreshNotifications()]);
    if (state.notifications[0]?.title !== 'moi') throw new Error('chuông cũ ghi đè chuông mới: ' + JSON.stringify(state.notifications));
    state.token = '';
    await refreshNotifications();
    if (calls !== 2) throw new Error('đã đăng xuất vẫn gọi chuông');
  });

  // --- Modal đang lưu: đóng rồi mở form khác cũng không lưu trùng ---
  await check('modal đang lưu không lưu trùng khi mở form khác', async () => {
    const state = { pendingFaceMemberId: null };
    const form = {
      innerHTML: '',
      querySelectorAll: () => [],
      querySelector: (sel) => (sel.includes('submit') ? saveButton : null),
      onsubmit: null,
    };
    const saveButton = { disabled: false, textContent: '' };
    const els = {
      '#modalTitle': { textContent: '' },
      '#modalForm': form,
      '#modal': { classList: { add() {}, remove() {}, contains: () => false } },
    };
    global.$ = (sel) => els[sel];
    global.document = { querySelector: () => ({ classList: { remove() {} } }), querySelectorAll: () => [] };
    global.FormData = class { entries() { return []; } };
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    async function loadAll() {}
    function stopEnrollCamera() {}
    let modalSeq = 0; let vietqrSeq = 0; let vietqrTimer = null; let vietqrRefreshTimer = null;
    let modalSaving = false;
    eval([
      grab(/function scheduleAfterModal\(fn, delayMs = 350\) \{[\s\S]*?\n\}/),
      grab(/function openModal\(title, fieldsHtml, onSubmit, showSubmit = true\) \{[\s\S]*?\n\}/),
      grab(/function closeModal\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    let releaseFirst;
    const firstGate = new Promise((r) => { releaseFirst = r; });
    let firstSaves = 0; let secondSaves = 0;
    openModal('Thu tiền', '', async () => { firstSaves++; await firstGate; });
    const firstSubmit = form.onsubmit({ preventDefault() {} });
    closeModal(); // lễ tân đóng lúc đang lưu
    openModal('Thu tiền lần nữa', '', async () => { secondSaves++; });
    await form.onsubmit({ preventDefault() {} });
    if (secondSaves) throw new Error('lưu trùng trong lúc lượt lưu trước chưa xong');
    if (!toasts.some(([m, err]) => err && m.includes('Đang lưu'))) throw new Error('không báo đang lưu: ' + JSON.stringify(toasts));
    releaseFirst();
    await firstSubmit;
    await form.onsubmit({ preventDefault() {} });
    if (firstSaves !== 1 || secondSaves !== 1) throw new Error(`first=${firstSaves} second=${secondSaves}`);
  });

  // --- Hẹn mở hồ sơ/QR/gắn mặt sau lưu: form mới mở không bị ghi đè ---
  await check('hẹn mở modal sau lưu không ghi đè form mới', async () => {
    const state = { token: 't' };
    let modalSeq = 5;
    let modalHidden = true;
    global.$ = () => ({ classList: { contains: () => modalHidden } });
    eval(grab(/function scheduleAfterModal\(fn, delayMs = 350\) \{[\s\S]*?\n\}/));
    let fired = 0;
    scheduleAfterModal(() => { fired++; }, 5);
    modalSeq = 6; // modal vừa lưu đã đóng
    await sleep(30);
    if (fired !== 1) throw new Error('không mở khi modal đã đóng bình thường');
    scheduleAfterModal(() => { fired++; }, 5);
    modalSeq = 8; // đóng + người dùng mở form khác
    modalHidden = false;
    await sleep(30);
    if (fired !== 1) throw new Error('hẹn cũ ghi đè form người dùng vừa mở');
    // Các chỗ hẹn cũ phải đi qua helper này
    for (const name of ['startTrialPrompt', 'addMeasurementPrompt', 'freezeSubscription', 'cancelSubscription', 'transferSubscription', 'newSubscription', 'renewSubscription', 'changeSubscription', 'skipCameraEnroll', 'createMemberWithPlan']) {
      const fn = grab(new RegExp(`(?:async )?function ${name}\\([^)]*\\) \\{[\\s\\S]*?\\n\\}`));
      if (/setTimeout\(\(\) => (openMemberDetail|newPayment|showFaceEnroll)/.test(fn)) {
        throw new Error(`${name} còn hẹn mở modal trực tiếp không qua scheduleAfterModal`);
      }
    }
  });

  // --- Gắn mặt chờ: chỉ đóng đúng modal đăng ký mặt, không đóng modal khác ---
  await check('gắn mặt chờ không đóng modal khác', async () => {
    const state = {
      token: 't', lastFaceEventId: 0, pendingFaceMemberId: 9,
      pendingFaceModalSeq: 3, modalSeq: 5, // người dùng đang mở modal khác
      scanToastQueue: [], scanToastShowing: false,
    };
    async function api(path) {
      if (path.startsWith('/api/face-events')) return [{ id: 1, result: 'rejected', member_id: null, external_member_id: 'NEWFACE' }];
      if (path === '/api/members/9/face-code') return {};
      throw new Error('unexpected ' + path);
    }
    async function loadAll() {}
    function toast() {}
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
    if (closed) throw new Error('gắn mặt xong đóng nhầm modal người dùng đang mở');
    if (state.pendingFaceMemberId !== null) throw new Error('gắn xong vẫn còn trạng thái chờ');
    const enroll = grab(/function showFaceEnroll\(member\) \{[\s\S]*?\n\}/);
    if (!enroll.includes('pendingFaceModalSeq')) throw new Error('showFaceEnroll không ghi modal chờ');
  });

  // --- QR trả đủ: tải lại xong mà modal đã đổi thì không đóng modal mới;
  //     sửa số tiền phải vô hiệu lượt hỏi QR cũ ngay ---
  await check('QR trả đủ không đóng modal mới + sửa tiền hủy lượt hỏi cũ', async () => {
    const boxEl = { innerHTML: '' };
    const statusEl = { textContent: '' };
    global.$ = (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#vietqrStatus' ? statusEl : { classList: { contains: () => false }, elements: { method: { value: 'transfer' } } });
    const esc = (s) => String(s ?? '');
    let vietqrTimer = null; let vietqrSeq = 0; let vietqrRefreshTimer = null;
    let closed = 0;
    function closeModal() { closed++; }
    function toast() {}
    async function loadAll() { vietqrSeq++; } // người dùng đóng/mở modal khác lúc tải lại
    async function api(path) {
      if (path.startsWith('/api/vietqr?')) return { url: 'https://img.vietqr.io/x.png', code: 'HD000001' };
      if (path.startsWith('/api/vietqr/status')) return { paid: true, amount: 300000, fully_paid: true, debt_vnd: 0 };
      throw new Error('unexpected ' + path);
    }
    const realSetInterval = global.setInterval;
    global.setInterval = (fn, ms) => realSetInterval(fn, 10);
    try {
      eval([
        grab(/function refreshVietqr\(\) \{[\s\S]*?\n\}/),
        grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
        grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
        grab(/const legacyNumber = [^\n]+/),
        grab(/const nonnegativeInt = [^\n]+/),
        grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
      ].join('\n'));
      const select = { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) };
      await toggleVietqr(select);
      await sleep(80);
      if (closed) throw new Error('QR trả đủ đóng nhầm modal mới sau khi tải lại');
      const seqBefore = vietqrSeq;
      refreshVietqr();
      if (vietqrSeq === seqBefore) throw new Error('sửa số tiền chưa vô hiệu lượt hỏi QR cũ ngay');
      if (vietqrTimer !== null) throw new Error('sửa số tiền chưa dừng timer hỏi QR cũ');
      clearTimeout(vietqrRefreshTimer);
    } finally {
      global.setInterval = realSetInterval;
      if (vietqrTimer) clearInterval(vietqrTimer);
    }
  });

  // --- Thao tác thành công nhưng tải lại lỗi: không báo như thao tác thất bại ---
  await check('thành công + tải lại lỗi không báo thất bại', async () => {
    global.confirm = () => true;
    const calls = [];
    async function api(path) {
      calls.push(path);
      if (path.includes('/checkout')) return { member_id: 5, member_code: 'HV0005', member_name: 'Nam', checkout_at: '2026-01-01 10:00:00', checkin_at: '2026-01-01 09:00:00' };
      if (path.includes('/resume')) return { member_id: 5 };
      return {};
    }
    async function loadAll() { throw new Error('mạng chập lúc tải lại'); }
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    let scanToasts = 0;
    function showScanToast() { scanToasts++; }
    let detailOpened = 0;
    async function openMemberDetail() { detailOpened++; }
    const state = { token: 't', faceEvents: [{ id: 7, external_member_id: 'FACE7' }], members: [{ id: 3, status: 'expired' }, { id: 5, status: 'active' }], subscriptions: [{ id: 2 }] };
    global.$ = () => ({ value: '3' });
    eval([
      grab(/async function reloadAfterAction\(successMessage = ''\) \{[\s\S]*?\n\}/),
      grab(/async function checkout\(id\) \{[\s\S]*?\n\}/),
      grab(/async function resumeSubscription\(id\) \{[^\n]+/),
      grab(/async function deleteMember\(id\) \{[^\n]+/),
      grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/),
      grab(/async function deleteFaceEvent\(eventId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await checkout(11);
    if (!scanToasts) throw new Error('check-out xong mà tải lại lỗi thì mất toast ra về');
    await resumeSubscription(2);
    await deleteMember(5);
    await assignFaceCode(7);
    await deleteFaceEvent(7);
    const bad = toasts.filter(([m, err]) => err && !m.includes('tải lại'));
    if (bad.length) throw new Error('báo thao tác thất bại dù đã thành công: ' + JSON.stringify(bad));
    if (!toasts.some(([m]) => m.includes('tải lại'))) throw new Error('không báo tải lại lỗi: ' + JSON.stringify(toasts));
  });

  // --- Toast quét tay không ghi đè toast đang hiện, phải xếp hàng ---
  await check('toast quét mới xếp hàng khi đang hiện toast khác', () => {
    const fn = grab(/function showScanToast\(event, durationMs = 7000\) \{[\s\S]*?\n\}/);
    const head = fn.slice(0, 700);
    if (!/scanToastShowing/.test(head) || !/scanToastQueue\.push/.test(head)) {
      throw new Error('showScanToast ghi đè toast đang hiện thay vì xếp hàng');
    }
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit59 js logic 2');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
