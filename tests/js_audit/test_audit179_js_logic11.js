// Vòng 179 — logic giao diện JS sâu lần mười một.
// QR1: QR thu một phần (100k trên hóa đơn nợ 300k) không bị tạo lại
//   thành 300k ở lượt poll đầu khi nợ không đổi.
// QR2: QR đầy 300k, thu tay một phần ở quầy khác còn nợ 200k thì tạo
//   lại đúng 1 lần theo số còn nợ (hành vi vòng 173 giữ nguyên).
// QR3: tạo lại QR lỗi mạng thì lần poll sau thử lại, không nuốt.
// SRCH: gõ từ khóa mới ở ô tìm kiếm toàn app là bỏ kết quả cũ ngay
//   (ẩn hộp kết quả), tìm lỗi mạng cũng không hiện kết quả cũ.
// LOGOUT: đăng xuất xóa cả state.vietqr (không chỉ vietqrSettings),
//   để form VietQR của phiên sau không lấy lại số tài khoản phiên cũ
//   khi tải cài đặt lỗi mạng.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  if (src.slice(start - 6, start) === 'async ') start -= 6; // giữ từ khóa async
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}
function grabStmt(marker) {
  const start = src.indexOf(marker);
  if (start < 0) throw new Error('không tìm thấy: ' + marker);
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 2); }
  }
  throw new Error('không đóng được câu lệnh ' + marker);
}
const realSetTimeout = global.setTimeout;
const realSetInterval = global.setInterval;
global.setTimeout = (fn, ms) => realSetTimeout(fn, Math.min(ms || 0, 10));
global.setInterval = (fn, ms) => realSetInterval(fn, 40);
const sleep = (ms) => new Promise((r) => realSetTimeout(r, ms));
const failures = [];
function check(name, cond, detail) {
  if (cond) console.log('OK: ' + name);
  else { console.error('FAIL: ' + name + (detail ? ' — ' + detail : '')); failures.push(name); }
}

(async () => {
  // ---------- Phần QR ----------
  const qrPieces = [
    grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
    'let vietqrTimer = null;',
    'let vietqrSeq = 0; let vietqrRefreshTimer = null;',
    'let modalSeq = 0;',
    grabFn('closeModal'),
    grabFn('esc'),
    grabFn('cleanLegacyText'),
    grabFn('cleanLegacyKey'),
    grabFn('legacyBool'),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grabFn('invoiceStatus'),
    grabFn('invoiceDebt'),
    grabFn('toggleVietqr'),
  ].join('\n');
  const qrImgEl = { src: '' };
  const qrBoxEl = {
    _html: '',
    set innerHTML(v) { this._html = v; const m = String(v).match(/<img[^>]*src="([^"]*)"/); if (m) qrImgEl.src = m[1]; },
    get innerHTML() { return this._html; },
    querySelector(sel) { return sel === 'img' ? qrImgEl : null; },
  };
  const qrStatusEl = { textContent: '' };
  const qrModalEl = { classList: { add() {}, remove() {}, contains() { return false; } } };
  global.document = { querySelector: (sel) => {
    if (sel === '#vietqrBox') return qrBoxEl;
    if (sel === '#vietqrStatus') return qrStatusEl;
    if (sel === '#modal') return qrModalEl;
    if (sel === '.modal-card') return { classList: { add() {}, remove() {} } };
    return null;
  } };
  const qrAmounts = [];
  let qrStatusDebt = 300000;
  let qrFailNext = false;
  let qrStatusCalls = 0;
  async function qrApi(path) {
    if (path.startsWith('/api/vietqr?')) {
      const amount = Number(new URL('http://x' + path).searchParams.get('amount') || 0);
      if (qrFailNext) { qrFailNext = false; throw new Error('tạo QR lỗi'); }
      qrAmounts.push(amount);
      return { url: 'https://img.vietqr.io/QR-' + amount, code: 'HD000001' };
    }
    if (path.startsWith('/api/vietqr/status')) { qrStatusCalls++; return { paid: false, debt_vnd: qrStatusDebt }; }
    throw new Error('unexpected ' + path);
  }
  eval(qrPieces + `
    const api = qrApi;
    const toast = () => {};
    const loadAll = async () => {};
    const stopEnrollCamera = () => {};
    const state = { pendingFaceMemberId: null, invoices: [{ id: 1, status: 'unpaid', debt_vnd: 300000, total_vnd: 300000, discount_vnd: 0, paid_vnd: 0 }] };
    ;globalThis.__qrTest = (async () => {
      const results = {};
      // QR1: thu một phần 100k, nợ không đổi 300k -> QR giữ 100k.
      qrAmounts.length = 0; qrStatusDebt = 300000; qrStatusCalls = 0;
      await toggleVietqr({ value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '100000' } }) });
      await sleep(250);
      results.qr1Amounts = [...qrAmounts];
      results.qr1Img = qrImgEl.src;
      results.qr1Polls = qrStatusCalls;
      closeModal();
      // QR2: QR đầy 300k, thu tay 100k còn nợ 200k -> tạo lại đúng 1 lần 200k.
      qrAmounts.length = 0; qrStatusDebt = 200000; qrStatusCalls = 0;
      await toggleVietqr({ value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) });
      await sleep(250);
      results.qr2Amounts = [...qrAmounts];
      results.qr2Img = qrImgEl.src;
      results.qr2Status = qrStatusEl.textContent;
      closeModal();
      // QR3: tạo lại lỗi lần đầu -> lần poll sau thử lại rồi thành công đúng 1 lần.
      qrAmounts.length = 0; qrStatusDebt = 200000; qrStatusCalls = 0;
      await toggleVietqr({ value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) });
      qrFailNext = true;
      await sleep(300);
      results.qr3Amounts = [...qrAmounts];
      results.qr3Img = qrImgEl.src;
      closeModal();
      return results;
    })();
  `);
  const qr = await globalThis.__qrTest;
  check('QR1 thu một phần giữ QR 100k khi nợ không đổi', qr.qr1Polls >= 2 && qr.qr1Amounts.length === 1 && qr.qr1Amounts[0] === 100000 && qr.qr1Img === 'https://img.vietqr.io/QR-100000', JSON.stringify(qr.qr1Amounts) + ' img=' + qr.qr1Img + ' polls=' + qr.qr1Polls);
  check('QR2 thu tay một phần tạo lại QR 200k đúng 1 lần', qr.qr2Amounts.length === 2 && qr.qr2Amounts[0] === 300000 && qr.qr2Amounts[1] === 200000 && qr.qr2Img === 'https://img.vietqr.io/QR-200000' && String(qr.qr2Status).includes('200.000'), JSON.stringify(qr.qr2Amounts));
  check('QR3 tạo lại lỗi được thử lại rồi thành công đúng 1 lần', qr.qr3Amounts.length === 2 && qr.qr3Amounts[1] === 200000 && qr.qr3Img === 'https://img.vietqr.io/QR-200000', JSON.stringify(qr.qr3Amounts));

  // ---------- Phần tìm kiếm toàn app ----------
  const searchPieces = [
    grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
    grabFn('esc'),
    grabFn('cleanLegacyText'),
    grabFn('cleanLegacyKey'),
    grabFn('safeAvatarPath'),
    grabFn('initials'),
    grabFn('avatarHtml'),
    grabFn('memberCell'),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const asObjectList = [^\n]+/),
    grabFn('renderGlobalSearchResults'),
    grabStmt("$('#globalSearch').addEventListener('input'"),
  ].join('\n');
  const searchBoxEl = {
    _html: '',
    hidden: true,
    classList: {
      add: (c) => { if (c === 'hidden') searchBoxEl.hidden = true; },
      remove: (c) => { if (c === 'hidden') searchBoxEl.hidden = false; },
      contains: (c) => (c === 'hidden' ? searchBoxEl.hidden : false),
    },
    set innerHTML(v) { this._html = v; },
    get innerHTML() { return this._html; },
  };
  const searchInputEl = { value: '', listeners: {} };
  global.document = { querySelector: (sel) => {
    if (sel === '#globalSearchResults') return searchBoxEl;
    if (sel === '#globalSearch') return { value: searchInputEl.value, addEventListener: (ev, fn) => { searchInputEl.listeners[ev] = fn; } };
    return null;
  } };
  let searchApiMode = 'ok';
  const searchToasts = [];
  eval(searchPieces + `
    let globalSearchTimer = null;
    let globalSearchResults = [{ id: 1, full_name: 'An', code: 'HV0001', avatar_path: '', phone: '0901' }];
    let globalSearchQuery = 'An';
    let globalSearchSeq = 0;
    let globalSearchResultsQuery = 'An';
    const api = async (path) => {
      if (searchApiMode === 'error') throw new Error('mất mạng');
      return [{ id: 2, full_name: 'Bình', code: 'HV0002', avatar_path: '', phone: '0902' }];
    };
    const toast = (msg) => searchToasts.push(msg);
    ;globalThis.__searchTest = (async () => {
      const results = {};
      renderGlobalSearchResults();
      results.beforeHidden = searchBoxEl.hidden;
      results.beforeHtmlHasAn = searchBoxEl.innerHTML.includes('An');
      // Gõ từ khóa mới: kết quả cũ phải biến mất ngay, trước khi timer chạy.
      searchInputEl.listeners.input({ target: { value: 'Bình' } });
      results.rightAfterInputEmpty = globalSearchResults.length === 0;
      results.rightAfterInputHidden = searchBoxEl.hidden;
      await sleep(60);
      results.afterFetchHasBinh = searchBoxEl.innerHTML.includes('Bình');
      results.afterFetchVisible = !searchBoxEl.hidden;
      // Gõ từ khóa khác, mạng lỗi: không hiện kết quả cũ (Bình) dưới từ khóa mới.
      searchApiMode = 'error';
      searchInputEl.listeners.input({ target: { value: 'Cường' } });
      results.errorInputHidden = searchBoxEl.hidden;
      await sleep(60);
      results.errorStillHidden = searchBoxEl.hidden;
      results.errorNoStaleBinh = !searchBoxEl.innerHTML.includes('Bình');
      results.errorToasted = searchToasts.length > 0;
      return results;
    })();
  `);
  const sr = await globalThis.__searchTest;
  check('SRCH gõ mới bỏ kết quả cũ ngay (trước khi fetch về)', sr.beforeHtmlHasAn && !sr.beforeHidden && sr.rightAfterInputEmpty && sr.rightAfterInputHidden, JSON.stringify(sr));
  check('SRCH kết quả mới về thì hiện đúng người mới', sr.afterFetchHasBinh && sr.afterFetchVisible, JSON.stringify(sr));
  check('SRCH tìm lỗi mạng không hiện kết quả cũ', sr.errorInputHidden && sr.errorStillHidden && sr.errorNoStaleBinh && sr.errorToasted, JSON.stringify(sr));

  // ---------- Phần đăng xuất ----------
  const logoutPieces = [
    grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
    'let modalSeq = 0; let vietqrSeq = 0; let vietqrTimer = null; let vietqrRefreshTimer = null;',
    'let loadAllSeq = 0; let dashboardSeq = 0; let reportSeq = 0; let memberDetailSeq = 0;',
    'let globalSearchSeq = 0; let bellSeq = 0; let cameraGen = 0; let cameraStream = null;',
    'let enrollGen = 0; let enrollStream = null; let enrollTimer = null;',
    'let detailMember = null; let globalSearchResults = []; let globalSearchQuery = ""; let globalSearchResultsQuery = "";',
    grabFn('stopEnrollCamera'),
    grabFn('closeModal'),
    grabFn('logout'),
  ].join('\n');
  const fakeEl = () => ({
    value: '',
    dataset: {},
    elements: { password: { value: 'mat-khau-cu' }, secret_key: { placeholder: '' } },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return true; } },
    reset() {},
    textContent: '',
    className: '',
  });
  global.document = { querySelector: () => fakeEl() };
  eval(logoutPieces + `
    const api = async () => ({});
    const removeStored = () => {};
    const state = {
      token: 'token-cu', user: { username: 'admin', full_name: 'Admin' },
      members: [{ id: 1 }], vietqrSettings: null,
      vietqr: { bank: 'VCB', account: '123456', account_name: 'NGUYEN VAN A', configured: true },
      dahahiSettings: { domain: 'x' },
    };
    ;globalThis.__logoutTest = (() => {
      logout();
      return { vietqr: state.vietqr, vietqrSettings: state.vietqrSettings, token: state.token, members: state.members };
    })();
  `);
  const lo = globalThis.__logoutTest;
  check('LOGOUT xóa state.vietqr của phiên cũ', lo.vietqr === null || lo.vietqr === undefined, 'state.vietqr=' + JSON.stringify(lo.vietqr));
  check('LOGOUT xóa token + dữ liệu phiên cũ', lo.token === '' && Array.isArray(lo.members) && lo.members.length === 0, JSON.stringify(lo));

  if (failures.length) { console.error('179 FAIL: ' + failures.length + ' check rớt'); process.exit(1); }
  console.log('179 OK: QR thu một phần + tạo lại lỗi thử lại + tìm kiếm bỏ kết quả cũ + đăng xuất xóa state.vietqr');
  process.exit(0);
})().catch((e) => { console.error('179 FAIL:', e && e.stack || e); process.exit(1); });
