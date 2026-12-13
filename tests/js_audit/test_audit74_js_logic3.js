// Vòng 74: logic giao diện JS sâu lần ba — id chèn thẳng vào onclick
// (XSS nếu dữ liệu cũ/API trả id dạng chữ), user lưu localStorage sai
// dạng, đăng xuất còn mật khẩu/timer tìm kiếm/hẹn mở modal/toast phiên
// cũ, thành công một phần bị báo thất bại (tạo hội viên + thu tiền/gắn
// mặt, camera chụp xong tải lại lỗi, QR đã nhận tiền mà tải lại lỗi).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod', 'faceCodeText', 'faceCodeKey']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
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
  // --- XSS onclick: mọi id chèn vào handler phải ép Number ---
  await check('id trong onclick/onchange đều ép Number', () => {
    const bad = [];
    for (const m of src.matchAll(/on(?:click|change)="[^"]*\$\{([^}]*)\}/g)) {
      const expr = m[1].trim();
      if (expr === 'action') continue; // hằng nội bộ
      if (/^(Number\(|esc\(|nonnegativeInt\(|legacyId\()/.test(expr)) continue;
      if (/toast\(|showPage\(|dismissScanToast\(\)/.test(expr)) continue;
      if (expr.startsWith('pageMeta[')) continue; // chuông: page chỉ nhận khóa pageMeta (vòng 44)
      bad.push(expr);
    }
    if (bad.length) throw new Error('id chưa ép Number trong handler: ' + bad.slice(0, 8).join(' | '));
  });

  // --- localStorage user sai dạng: không nhận user rác/role lạ ---
  await check('storedUser chỉ nhận user đúng dạng', () => {
    const values = {
      ok: JSON.stringify({ username: 'admin', full_name: 'Quản trị', role: 'admin' }),
      str: JSON.stringify('admin'),
      arr: JSON.stringify([{ username: 'admin', role: 'admin' }]),
      badrole: JSON.stringify({ username: 'x', role: 'superuser' }),
      noname: JSON.stringify({ role: 'admin' }),
      numname: JSON.stringify({ username: 123, role: 'admin' }),
    };
    let current = '';
    global.localStorage = { getItem: () => current };
    eval([
      grab(/function storedText\(key\) \{[^\n]+/),
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
      grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
      grab(/function userIsActive\(value\) \{[\s\S]*?\n\}/),
      grab(/function normalizeStoredUser\(user\) \{[\s\S]*?\n\}/),
      grab(/function storedUser\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    current = values.ok;
    if (storedUser()?.username !== 'admin') throw new Error('user hợp lệ bị loại');
    // Username dạng số đời cũ là cùng chữ với dạng chuỗi (vòng 147).
    current = values.numname;
    if (storedUser()?.username !== '123') throw new Error('username số bị loại oan');
    for (const key of ['str', 'arr', 'badrole', 'noname']) {
      current = values[key];
      if (storedUser() !== null) throw new Error(`user sai dạng ${key} vẫn được nhận: ${JSON.stringify(storedUser())}`);
    }
  });

  // --- Đăng xuất: xóa mật khẩu đăng nhập + dừng timer tìm kiếm ---
  await check('đăng xuất xóa mật khẩu + timer tìm kiếm', async () => {
    const state = {
      token: 'tok', user: { username: 'admin' }, pendingFaceMemberId: null,
      scanToastQueue: [], scanToastShowing: false, scanToastTimer: null,
    };
    async function api() { return {}; }
    let vietqrTimer = null; let vietqrSeq = 0; let vietqrRefreshTimer = null;
    let loadAllSeq = 0; let dashboardSeq = 0; let reportSeq = 0;
    let memberDetailSeq = 0; let globalSearchSeq = 0; let bellSeq = 0;
    let detailMember = null;
    let globalSearchResults = []; let globalSearchQuery = ''; let globalSearchResultsQuery = '';
    let cameraStream = null; let cameraGen = 0;
    function closeModal() {}
    function removeStored() {}
    let searchFired = 0;
    let memberSearchTimer = setTimeout(() => { searchFired++; }, 20);
    let checkinSearchTimer = setTimeout(() => { searchFired++; }, 20);
    let globalSearchTimer = setTimeout(() => { searchFired++; }, 20);
    const passwordEl = { value: 'mat-khau-that' };
    const els = {
      '#loginForm': { elements: { password: passwordEl }, classList: { add() {}, remove() {} } },
    };
    global.$ = (sel) => els[sel] || { classList: { add() {}, remove() {} } };
    eval(grab(/function logout\(\) \{[\s\S]*?\n\}/));
    logout();
    await sleep(50);
    if (passwordEl.value !== '') throw new Error('mật khẩu còn nguyên ở form đăng nhập sau đăng xuất');
    if (searchFired) throw new Error('timer tìm kiếm phiên cũ vẫn chạy sau đăng xuất');
  });

  // --- Hẹn mở modal/toast sau lưu: đăng xuất rồi thì không mở nữa ---
  await check('hẹn mở modal sau đăng xuất không mở', async () => {
    const state = { token: '' };
    let modalSeq = 5;
    global.$ = () => ({ classList: { contains: () => true } });
    eval(grab(/function scheduleAfterModal\(fn, delayMs = 350\) \{[\s\S]*?\n\}/));
    let fired = 0;
    scheduleAfterModal(() => { fired++; }, 5);
    await sleep(30);
    if (fired) throw new Error('hẹn mở modal chạy khi đã đăng xuất');
    state.token = 't';
    scheduleAfterModal(() => { fired++; }, 5);
    modalSeq = 6;
    await sleep(30);
    if (fired !== 1) throw new Error('hẹn mở modal bình thường không chạy');
  });

  await check('check-out xong đã đăng xuất không hiện toast phiên cũ', async () => {
    const state = { token: 't' };
    async function api() {
      state.token = ''; // đăng xuất trong lúc check-out đang chờ mạng
      return { member_id: 5, member_code: 'HV0005', member_name: 'Nam', checkout_at: '2026-01-01 10:00:00', checkin_at: '2026-01-01 09:00:00' };
    }
    async function loadAll() {}
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    let scanToasts = 0;
    function showScanToast() { scanToasts++; }
    eval(grab(/async function checkout\(id\) \{[\s\S]*?\n\}/));
    await checkout(11);
    if (scanToasts) throw new Error('toast check-out hiện trên màn đăng nhập');
    const checkinFn = grab(/function newCheckin\(memberId = ''\) \{[\s\S]*?\n\}/);
    if (!/state\.token/.test(checkinFn.slice(checkinFn.indexOf('setTimeout')))) {
      throw new Error('toast check-in tay hẹn giờ không xét đăng xuất');
    }
  });

  // --- Tạo hội viên + gói: tải lại/thu tiền ngay lỗi không báo thất bại toàn bộ ---
  await check('tạo hội viên thành công một phần không báo thất bại', async () => {
    const state = { token: 't', invoices: [] };
    const calls = [];
    let paymentFails = false;
    async function api(path) {
      calls.push(path);
      if (path === '/api/members') return { id: 7 };
      if (path === '/api/subscriptions') return { id: 9, member_id: 7 };
      if (path === '/api/invoices') return [{ id: 3, subscription_id: 9, debt_vnd: 300000 }];
      if (path === '/api/payments') {
        if (paymentFails) throw new Error('mạng chập lúc thu tiền');
        return {};
      }
      throw new Error('unexpected ' + path);
    }
    async function loadAll() { throw new Error('mạng chập lúc tải lại'); }
    const warnings = [];
    function toast(msg, err) { warnings.push([msg, err]); }
    const scheduled = [];
    function scheduleAfterModal(fn) { scheduled.push(fn); }
    function newPayment() {}
    eval([grab(/async function settleInvoicePayment\(subscriptionId, data, amountName = 'paid_amount'\) \{[\s\S]*?\n\}/), grab(/async function createMemberWithPlan\(data\) \{[\s\S]*?\n\}/)].join('\n'));
    const member = await createMemberWithPlan({ full_name: 'Nam', plan_id: '1', paid_amount: '300000' });
    if (member.id !== 7) throw new Error('tải lại lỗi làm mất hội viên vừa tạo');
    if (!calls.includes('/api/payments')) throw new Error('tải lại lỗi thì không thu tiền ngay nữa');
    paymentFails = true;
    calls.length = 0;
    const member2 = await createMemberWithPlan({ full_name: 'Nam2', plan_id: '1', paid_amount: '300000' });
    if (member2.id !== 7) throw new Error('thu tiền ngay lỗi bị báo như tạo hội viên thất bại');
    scheduled.forEach((fn) => fn());
    if (!warnings.some(([m, err]) => err && m.includes('thu tiền'))) {
      throw new Error('không cảnh báo thu tiền ngay lỗi: ' + JSON.stringify(warnings));
    }
  });

  // --- Thêm hội viên từ mặt lạ: gắn mã mặt lỗi không báo thất bại toàn bộ ---
  await check('gắn mã mặt lỗi sau khi tạo hội viên không báo thất bại', async () => {
    const state = {
      token: 't',
      faceEvents: [{ id: 4, external_member_id: 'FACE4', result: 'rejected', member_id: null }],
      consumedFaceEvents: null,
    };
    async function api(path) {
      if (path === '/api/members/7/face-code') throw new Error('mã mặt đã của người khác');
      return {};
    }
    async function createMemberWithPlan() { return { id: 7 }; }
    function memberForm() { return ''; }
    function faceEventImage() { return ''; }
    function latestUnknownFace() { return null; }
    let onSubmit = null;
    function openModal(title, fields, submit) { onSubmit = submit; }
    const warnings = [];
    function toast(msg, err) { warnings.push([msg, err]); }
    const scheduled = [];
    function scheduleAfterModal(fn) { scheduled.push(fn); }
    eval(grab(/function newMemberFromFace\(eventId\) \{[\s\S]*?\n\}/));
    newMemberFromFace(4);
    const member = await onSubmit({ full_name: 'Nam' });
    if (member.id !== 7) throw new Error('gắn mặt lỗi làm mất hội viên vừa tạo');
    scheduled.forEach((fn) => fn());
    if (!warnings.some(([m, err]) => err && m.includes('gắn'))) {
      throw new Error('không cảnh báo gắn mã mặt lỗi: ' + JSON.stringify(warnings));
    }
  });

  // --- Camera chụp xong tải lại lỗi: báo rõ, không unhandled rejection ---
  await check('camera chụp xong tải lại lỗi báo rõ', async () => {
    const state = { token: 't', faceEvents: [], lastFaceEventId: 1 };
    const video = { videoWidth: 640, readyState: 4, srcObject: null };
    const status = { textContent: '' };
    global.$ = (sel) => (sel === '#enrollVideo' ? video : status);
    global.document = {
      createElement: () => ({
        width: 0, height: 0,
        getContext: () => ({ drawImage() {} }),
        toDataURL: () => 'data:image/jpeg;base64,x',
      }),
    };
    Object.defineProperty(global, 'navigator', {
      configurable: true,
      value: {
        mediaDevices: {
          getUserMedia: async () => ({ getTracks: () => [{ stop() {}, addEventListener() {} }] }),
        },
      },
    });
    function openModal() {}
    function frameQuality() { return { ok: true, message: 'nét' }; }
    let enrollStream = null; let enrollTimer = null; let enrollGen = 0;
    function stopEnrollCamera() { if (enrollTimer) clearInterval(enrollTimer); enrollTimer = null; }
    async function api() { return {}; }
    async function loadAll() { throw new Error('mạng chập lúc tải lại'); }
    function newMemberFromFace() {}
    function lanScannerConnected() { return false; }
    function showLanEnroll() {}
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    const realSetInterval = global.setInterval;
    let intervalFn = null;
    global.setInterval = (fn) => { intervalFn = fn; return 1; };
    try {
      eval(grab(/async function showCameraEnroll\(\) \{[\s\S]*?\n\}/));
      await showCameraEnroll();
      await intervalFn(); await intervalFn(); await intervalFn();
    } finally {
      global.setInterval = realSetInterval;
    }
    if (!toasts.some(([, err]) => err) && !/lỗi|chưa nhận/i.test(status.textContent)) {
      throw new Error(`tải lại lỗi im lặng: status="${status.textContent}" toasts=${JSON.stringify(toasts)}`);
    }
  });

  // --- QR đã nhận tiền mà tải lại lỗi: vẫn báo đã nhận + đóng khung ---
  await check('QR nhận tiền xong tải lại lỗi vẫn báo thành công', async () => {
    const state = { invoices: [] };
    const boxEl = { innerHTML: '' };
    const statusEl = { textContent: '' };
    global.$ = (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#vietqrStatus' ? statusEl : { classList: { contains: () => false }, elements: { method: { value: 'transfer' } } });
    const esc = (s) => String(s ?? '');
    let vietqrTimer = null; let vietqrSeq = 0; let vietqrRefreshTimer = null;
    let closed = 0;
    function closeModal() { closed++; }
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    async function loadAll() { throw new Error('mạng chập lúc tải lại'); }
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
    } finally {
      global.setInterval = realSetInterval;
      if (vietqrTimer) clearInterval(vietqrTimer);
      clearTimeout(vietqrRefreshTimer);
    }
    if (!closed) throw new Error('đã nhận tiền mà khung QR không đóng vì tải lại lỗi');
    if (/Chưa kiểm tra được/.test(statusEl.textContent)) {
      throw new Error('đã nhận tiền lại báo chưa kiểm tra được: ' + statusEl.textContent);
    }
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit74 js logic 3');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
