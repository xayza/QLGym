// Vòng 224 — JS sâu lần mười sáu: race phiên/lượt tải, form/modal, QR poll,
// poll quét mặt, guard đối tượng đã cũ, id biến thể, trang Vé ngày.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('missing ' + re); return m[0]; }
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('missing fn ' + name);
  if (src.slice(start - 6, start) === 'async ') start -= 6;
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
const helpers = [
  grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'), grabFn('faceCodeText'), grabFn('faceCodeKey'),
  grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/), grabFn('canonicalRole'), grabFn('esc'),
  grabFn('legacyBool'), grab(/const asObjectList = [^\n]+/),
  grabFn('invoiceStatus'), grabFn('invoiceDebt'), grabFn('moneyDigits'),
].join('\n');
let failures = 0;
function check(name, cond, detail) {
  console.log((cond ? 'OK: ' : 'FAIL: ') + name + (cond ? '' : ' — ' + detail));
  if (!cond) failures++;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const deferred = () => { let resolve, reject; const promise = new Promise((res, rej) => { resolve = res; reject = rej; }); return { promise, resolve, reject }; };

(async () => {
  // A1: bán vé chưa trả -> hẹn mở thu tiền phải chờ hóa đơn vào state
  {
    globalThis.__a = { state: { token: 't1', dayTickets: { price_vnd: 50000, today_tickets: [], leads: [] }, invoices: [] },
      submit: null, scheduled: null, opened: [], loadCalls: 0 };
    const pieces = [helpers, grabFn('sellDayTicket')].join('\n');
    eval(pieces + `
      const state = globalThis.__a.state; const toast = () => {}; const showPage = () => {};
      const money = (v) => String(v);
      const openModal = (t, h, fn) => { globalThis.__a.submit = fn; };
      const api = async () => ({ id: 3, invoice_id: 9, is_paid: false });
      const scheduleAfterModal = (fn) => { globalThis.__a.scheduled = fn; };
      const loadAll = async () => { globalThis.__a.loadCalls++;
        state.invoices = [{ id: 9, status: 'unpaid', debt_vnd: 50000 }]; return true; };
      const newPayment = (id) => globalThis.__a.opened.push({ id,
        present: state.invoices.some((i) => legacyId(i.id) === legacyId(id)) });
      sellDayTicket();
      globalThis.__a.run = (async () => { await globalThis.__a.submit(
        { full_name: 'A', phone: '0901', method: 'transfer', paid: false });
        await globalThis.__a.scheduled(); })();
    `);
    await globalThis.__a.run;
    check('A1 QR vé ngày mở sau khi hóa đơn đã vào state',
      globalThis.__a.opened.length === 1 && globalThis.__a.opened[0].present,
      JSON.stringify(globalThis.__a.opened));
  }
  // A2/A3: newPayment(0)/newSale(0) không rơi sang đối tượng đầu danh sách
  {
    globalThis.__a2 = { state: { token: 't1',
      invoices: [{ id: 5, status: 'unpaid', debt_vnd: 100000, total_vnd: 100000 }],
      products: [{ id: 7, name: 'Nước', price_vnd: 10000, stock: 3, is_active: 1 }] },
      modals: [], toasts: [] };
    const pieces = [helpers, grabFn('productIsActive'), grabFn('newPayment'), grabFn('newSale')].join('\n');
    eval(pieces + `
      const state = globalThis.__a2.state; const money = (v) => String(v);
      const toast = (m, e) => globalThis.__a2.toasts.push(m);
      const openModal = (t) => globalThis.__a2.modals.push(t);
      const invoiceOptions = () => ''; const memberOptions = () => '';
      const api = async () => ({});
      newPayment(0); newSale(0);
      globalThis.__a2.afterBad = [...globalThis.__a2.modals];
      newPayment(); newSale();
    `);
    check('A2 newPayment(0)/newSale(0) không mở nhầm đối tượng đầu',
      globalThis.__a2.afterBad.length === 0, JSON.stringify(globalThis.__a2.afterBad));
    check('A3 newPayment()/newSale() không chỉ định vẫn mở form',
      globalThis.__a2.modals.length === 2, JSON.stringify(globalThis.__a2.modals));
  }
  // A4: QR poll nợ giảm -> ô số tiền đồng bộ số còn nợ; lỗi poll cũ được xóa khi poll sau thành công
  {
    const img = { src: '' };
    const box = { _html: '', set innerHTML(v) { this._html = v; }, get innerHTML() { return this._html; },
      querySelector: (s) => (s === 'img' ? img : null) };
    const statusEl = { textContent: '' };
    const amountInput = { value: '300000' };
    const form = { invoice_id: { value: '1' }, amount_vnd: amountInput };
    global.document = { querySelector: (s) => s === '#vietqrBox' ? box : s === '#vietqrStatus' ? statusEl : null };
    globalThis.__qr = { state: { invoices: [{ id: 1, status: 'unpaid', debt_vnd: 300000, total_vnd: 300000 }] },
      intervalFn: null, statusMode: 'error' };
    const realSetInterval = global.setInterval, realClearInterval = global.clearInterval;
    global.setInterval = (fn) => { globalThis.__qr.intervalFn = fn; return 1; };
    global.clearInterval = () => {};
    const pieces = [helpers, 'let vietqrTimer = null; let vietqrSeq = 0; let vietqrRefreshTimer = null;',
      grabFn('toggleVietqr')].join('\n');
    globalThis.__qr.form = form;
    eval(pieces + `
      const state = globalThis.__qr.state; const $ = (s) => document.querySelector(s);
      const toast = () => {}; const loadAll = async () => {}; const closeModal = () => {};
      const api = async (p) => {
        if (p.startsWith('/api/vietqr?')) return { url: 'qr://x', code: 'HD000001' };
        if (globalThis.__qr.statusMode === 'error') throw new Error('SePay lỗi');
        if (globalThis.__qr.statusMode === 'same') return { paid: false, debt_vnd: 300000 };
        return { paid: true, fully_paid: false, debt_vnd: 200000 };
      };
      globalThis.__qr.run2 = (async () => {
        await toggleVietqr({ value: 'transfer', closest: () => globalThis.__qr.form });
        await globalThis.__qr.intervalFn();
        globalThis.__qr.afterError = document.querySelector('#vietqrStatus').textContent;
        globalThis.__qr.statusMode = 'same';
        await globalThis.__qr.intervalFn();
        globalThis.__qr.afterSame = document.querySelector('#vietqrStatus').textContent;
        globalThis.__qr.statusMode = 'partial';
        await globalThis.__qr.intervalFn();
      })();
    `);
    await globalThis.__qr.run2;
    global.setInterval = realSetInterval; global.clearInterval = realClearInterval;
    check('A4 QR poll thành công xóa thông báo lỗi cũ',
      globalThis.__qr.afterError.includes('SePay') && globalThis.__qr.afterSame === '',
      JSON.stringify({ e: globalThis.__qr.afterError, s: globalThis.__qr.afterSame }));
    check('A5 QR nợ giảm đồng bộ ô số tiền còn nợ',
      amountInput.value === '200.000', amountInput.value);
  }

  // B: logout xóa DOM/input vé ngày của phiên cũ
  {
    const els = {};
    const mk = () => ({ innerHTML: 'DỮ LIỆU CŨ', textContent: 'CŨ', value: '0901234567',
      dataset: { dirty: '1' }, classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
      elements: { password: { value: 'x' } }, reset() {} });
    global.document = { querySelector: (s) => els[s] || (els[s] = mk()),
      querySelectorAll: () => [] };
    globalThis.__b = { state: { token: 't1', user: { role: 'admin' } } };
    const pieces = [helpers,
      'let loadAllSeq=0, dashboardSeq=0, reportSeq=0, memberDetailSeq=0, globalSearchSeq=0, bellSeq=0;',
      'let detailMember=null, globalSearchResults=[], globalSearchQuery="", globalSearchResultsQuery="";',
      'let cameraGen=0, cameraStream=null, vietqrSeq=0, vietqrTimer=null, vietqrRefreshTimer=null;',
      'let memberSearchTimer=null, checkinSearchTimer=null, globalSearchTimer=null;',
      grabFn('logout')].join('\n');
    eval(pieces + `
      const state = globalThis.__b.state; const $ = (s) => document.querySelector(s);
      const api = async () => ({}); const closeModal = () => {}; const removeStored = () => {};
      logout();
    `);
    check('B1 logout xóa bảng vé ngày phiên cũ',
      els['#dayTicketsTodayTable']?.innerHTML === '' && els['#dayTicketLeadsTable']?.innerHTML === '',
      JSON.stringify({ t: els['#dayTicketsTodayTable']?.innerHTML, l: els['#dayTicketLeadsTable']?.innerHTML }));
    check('B2 logout xóa ô giá/tìm vé ngày phiên cũ',
      els['#dayTicketPrice']?.value === '' && els['#dayTicketSearch']?.value === ''
        && !els['#dayTicketPrice']?.dataset?.dirty,
      JSON.stringify({ p: els['#dayTicketPrice']?.value, s: els['#dayTicketSearch']?.value }));
  }

  // C1: setLeadStatus hai lượt liên tiếp chạy tuần tự, không đảo thứ tự
  {
    const first = deferred();
    globalThis.__c = { state: { token: 't1' }, calls: [], reloads: 0, renders: 0, first };
    const pieces = [helpers, 'const leadStatusChains = new Map(); const leadStatusVersions = new Map();', grabFn('setLeadStatus')].join('\n');
    eval(pieces + `
      const state = globalThis.__c.state; const toast = () => {};
      const renderDayTickets = () => { globalThis.__c.renders++; };
      const reloadAfterAction = async () => { globalThis.__c.reloads++; };
      const api = (p, opts) => { globalThis.__c.calls.push(JSON.parse(opts.body).lead_status);
        return globalThis.__c.calls.length === 1 ? globalThis.__c.first.promise : Promise.resolve({}); };
      globalThis.__c.p1 = setLeadStatus(7, 'contacted');
      globalThis.__c.p2 = setLeadStatus(7, 'not_interested');
    `);
    // first deferred gắn sau eval không dùng được trong api closure trên; kiểm tra số call đã gửi ngay
    await sleep(10);
    const sentImmediately = globalThis.__c.calls.length;
    first.resolve({});
    await sleep(10);
    check('C1 đổi trạng thái chăm sóc liên tiếp không gửi chồng',
      sentImmediately === 1, 'calls=' + JSON.stringify(globalThis.__c.calls));
  }
  // C2: setLeadStatus lỗi thì render lại để select về giá trị cũ
  {
    globalThis.__c2 = { state: { token: 't1' }, renders: 0, toasts: [] };
    const pieces = [helpers, 'const leadStatusChains = new Map(); const leadStatusVersions = new Map();', grabFn('setLeadStatus')].join('\n');
    eval(pieces + `
      const state = globalThis.__c2.state;
      const toast = (m, e) => globalThis.__c2.toasts.push(m);
      const renderDayTickets = () => { globalThis.__c2.renders++; };
      const reloadAfterAction = async () => {};
      const api = async () => { throw new Error('mạng lỗi'); };
      globalThis.__c2.run = setLeadStatus(7, 'contacted');
    `);
    await globalThis.__c2.run;
    check('C2 setLeadStatus lỗi render lại select về cũ',
      globalThis.__c2.renders >= 1 && globalThis.__c2.toasts.length === 1,
      JSON.stringify(globalThis.__c2));
  }

  // D: renderDayTickets dedup id biến thể + giá dirty + tìm SĐT +84/chữ số Ả Rập
  {
    const price = { value: '70.000', placeholder: '', dataset: { dirty: '1' } };
    const search = { value: '' };
    const todayTable = {}, leadsTable = {};
    const els = { '#dayTicketPrice': price, '#dayTicketSearch': search,
      '#dayTicketsTodayTable': todayTable, '#dayTicketLeadsTable': leadsTable };
    global.document = { querySelector: (s) => els[s] || null, activeElement: null };
    const ticket = (id) => ({ id, member_id: 7, member_name: 'Khách A', member_phone: '0901234567',
      member_code: 'HV7', member_kind: 'lead', price_vnd: 50000, is_paid: true, invoice_id: 9 });
    const lead = (id) => ({ member_id: id, full_name: 'Khách A', phone: '0901234567', code: 'HV7',
      member_kind: 'lead', lead_status: 'contacted', ticket_count: 2, last_ticket_date: '2026-12-12',
      total_spent_vnd: 100000, has_ticket_today: true });
    globalThis.__d = { state: { checkins: [], dayTickets: { price_vnd: 50000,
      today_tickets: [ticket(3), ticket('３')], leads: [lead(7), lead('７')] } } };
    const pieces = [helpers, grabFn('dayTicketSearchText'), grabFn('renderDayTickets')].join('\n');
    eval(pieces + `
      const state = globalThis.__d.state; const $ = (s) => document.querySelector(s);
      const money = (v) => String(v); const legacyDateText = (v) => String(v || '');
      const memberCellButton = (n) => esc(n); const isInsideNow = () => false;
      const table = (el, h, rows) => { el.rows = rows; };
      globalThis.__d.render = renderDayTickets;
    `);
    globalThis.__d.render();
    check('D1 vé/leads trùng id biến thể chỉ hiện một dòng',
      todayTable.rows.length === 1 && leadsTable.rows.length === 1,
      JSON.stringify({ t: todayTable.rows.length, l: leadsTable.rows.length }));
    check('D2 giá vé đang sửa dở (dirty, mất focus) không bị render ghi đè',
      price.value === '70.000', price.value);
    search.value = '+84901'; globalThis.__d.render();
    const plus84 = todayTable.rows.length;
    search.value = '٠٩٠١'; globalThis.__d.render();
    check('D3 tìm vé ngày theo SĐT +84 và chữ số Ả Rập',
      plus84 === 1 && todayTable.rows.length === 1,
      JSON.stringify({ plus84, arabic: todayTable.rows.length }));
  }
  // D4: sửa giá trong lúc đang lưu không bị reload ghi đè
  {
    const price = { value: '60000', placeholder: '', dataset: {} };
    const search = { value: '' };
    const todayTable = {}, leadsTable = {};
    const els = { '#dayTicketPrice': price, '#dayTicketSearch': search,
      '#dayTicketsTodayTable': todayTable, '#dayTicketLeadsTable': leadsTable };
    global.document = { querySelector: (s) => els[s] || null, activeElement: null };
    const saveApi = deferred();
    globalThis.__d4 = { state: { token: 't1', checkins: [], dayTickets: { price_vnd: 60000, today_tickets: [], leads: [] } },
      saveApi };
    const pieces = [helpers, 'const inFlightActions = new Set();', grabFn('runActionOnce'), grabFn('dayTicketSearchText'),
      grabFn('renderDayTickets'), grabFn('saveDayTicketPrice')].join('\n');
    eval(pieces + `
      const state = globalThis.__d4.state; const $ = (s) => document.querySelector(s);
      const money = (v) => String(v); const legacyDateText = (v) => String(v || '');
      const memberCellButton = (n) => esc(n); const isInsideNow = () => false;
      const table = (el, h, rows) => { el.rows = rows; };
      const toast = () => {};
      const api = () => globalThis.__d4.saveApi.promise;
      const reloadAfterAction = async () => { renderDayTickets(); };
      globalThis.__d4.run = saveDayTicketPrice();
    `);
    await sleep(5);
    price.value = '70000'; price.dataset.dirty = '1';
    saveApi.resolve({});
    await globalThis.__d4.run;
    check('D4 sửa giá vé trong lúc lưu không mất phần vừa sửa',
      price.value === '70000' && price.dataset.dirty === '1', price.value);
  }


  // D5: đối tượng vé ngày đã cũ không mở form/gọi API sai người
  {
    globalThis.__d5 = { state: { token: 't1', plans: [{ id: 2, is_active: 1 }],
      dayTickets: { price_vnd: 50000, today_tickets: [], leads: [] } },
      modals: [], calls: [], toasts: [] };
    const pieces = [helpers, 'let detailMember = null; const inFlightActions = new Set();', grabFn('planIsActive'),
      grabFn('runActionOnce'), grabFn('sellDayTicket'), grabFn('convertDayTicketLead'),
      grabFn('checkinDayTicket'), grabFn('cancelDayTicket')].join('\n');
    eval(pieces + `
      const state = globalThis.__d5.state; const money = (v) => String(v);
      const toast = (m, e) => globalThis.__d5.toasts.push(m); const showPage = () => {};
      const openModal = (t) => globalThis.__d5.modals.push(t);
      const planOptions = () => ''; const localDateText = () => '2026-12-13';
      const confirm = () => true; const scheduleAfterModal = () => {};
      const loadAll = async () => {}; const reloadAfterAction = async () => {};
      const api = async (p) => { globalThis.__d5.calls.push(p); return {}; };
      sellDayTicket(7); convertDayTicketLead(7);
      globalThis.__d5.run = (async () => { await checkinDayTicket(7); await cancelDayTicket(3); })();
    `);
    await globalThis.__d5.run;
    check('D5 vé ngày đối tượng cũ không mở form/gọi API',
      globalThis.__d5.modals.length === 0 && globalThis.__d5.calls.length === 0,
      JSON.stringify({ modals: globalThis.__d5.modals, calls: globalThis.__d5.calls }));
  }

  // E: chuông mới không bị loadAll cũ (bắt đầu trước) ghi đè
  {
    global.document = { querySelector: () => null };
    const notifDeferred = deferred();
    globalThis.__e = { state: { token: 't1', user: { role: 'admin' }, members: [], checkins: [],
      faceEvents: [], notifications: [{ title: 'cu' }], lastFaceEventId: 0 }, notifDeferred, bellCalls: 0 };
    const pieces = [helpers, 'let loadAllSeq = 0; let bellSeq = 0;',
      grabFn('loadAll'), grabFn('refreshNotifications')].join('\n');
    eval(pieces + `
      const state = globalThis.__e.state; const $ = () => null;
      const renderAll = () => {}; const renderBell = () => {}; const loadReport = async () => true;
      const api = async (p) => {
        if (p === '/api/notifications') {
          globalThis.__e.bellCalls++;
          if (globalThis.__e.bellCalls === 1) return globalThis.__e.notifDeferred.promise;
          return [{ title: 'moi' }];
        }
        return [];
      };
      globalThis.__e.loadPromise = loadAll(true);
      globalThis.__e.bellPromise = refreshNotifications();
    `);
    await globalThis.__e.bellPromise;
    notifDeferred.resolve([{ title: 'rat-cu' }]);
    await globalThis.__e.loadPromise;
    check('E1 loadAll cũ không ghi đè chuông mới',
      globalThis.__e.state.notifications[0]?.title === 'moi',
      JSON.stringify(globalThis.__e.state.notifications));
  }

  // F: poll mặt trùng id biến thể không toast hai lần; gắn xong không toast đè pending B
  {
    global.document = { querySelector: () => null };
    globalThis.__f = { state: { token: 't1', members: [], checkins: [], faceEvents: [],
      lastFaceEventId: 100, pendingFaceMemberId: null, pendingFaceModalSeq: null, modalSeq: 1,
      scanToastQueue: [], scanToastShowing: false }, shown: [] };
    const pieces = [helpers, grabFn('faceResult'), grabFn('faceMemberExists'),
      grabFn('isPlaceholderFaceCode'), grabFn('trimScanToastQueue'), grabFn('pollFaceEventsOnce')].join('\n');
    eval(pieces + `
      const state = globalThis.__f.state; const toast = () => {}; const closeModal = () => {};
      const loadAll = async () => {}; const isKnownFaceCode = () => false;
      const showScanToast = (e) => globalThis.__f.shown.push(e.id);
      const api = async () => [
        { id: 101, member_id: null, external_member_id: 'FACE-9', result: 'rejected' },
        { id: '１０１', member_id: null, external_member_id: 'FACE-9', result: 'rejected' }];
      globalThis.__f.run = pollFaceEventsOnce();
    `);
    await globalThis.__f.run;
    check('F1 poll mặt trùng id biến thể chỉ toast một lần',
      globalThis.__f.shown.length === 1 && globalThis.__f.state.scanToastQueue.length === 0,
      JSON.stringify({ shown: globalThis.__f.shown, q: globalThis.__f.state.scanToastQueue.length }));
  }
  {
    const attach = deferred();
    globalThis.__f2 = { state: { token: 't1', members: [], checkins: [], faceEvents: [],
      lastFaceEventId: 100, pendingFaceMemberId: 7, pendingFaceModalSeq: 3, modalSeq: 3,
      scanToastQueue: [], scanToastShowing: false }, attach, toasts: [] };
    const pieces = [helpers, grabFn('faceResult'), grabFn('faceMemberExists'),
      grabFn('isPlaceholderFaceCode'), grabFn('trimScanToastQueue'), grabFn('pollFaceEventsOnce')].join('\n');
    eval(pieces + `
      const state = globalThis.__f2.state;
      const toast = (m) => globalThis.__f2.toasts.push(m); const closeModal = () => {};
      const loadAll = async () => {}; const isKnownFaceCode = () => false;
      const showScanToast = () => {};
      const api = async (p, opts) => {
        if (opts && opts.method === 'POST') return globalThis.__f2.attach.promise;
        return [{ id: 101, member_id: null, external_member_id: 'FACE-9', result: 'rejected' }];
      };
      globalThis.__f2.run = pollFaceEventsOnce();
    `);
    await sleep(5);
    globalThis.__f2.state.pendingFaceMemberId = 8;
    globalThis.__f2.state.pendingFaceModalSeq = 5;
    globalThis.__f2.state.modalSeq = 5;
    attach.resolve({});
    await globalThis.__f2.run;
    check('F2 gắn mặt A xong không toast đè modal chờ B',
      globalThis.__f2.toasts.length === 0, JSON.stringify(globalThis.__f2.toasts));
  }

  console.log(failures ? `FAIL ${failures} check` : 'OK audit224 js logic16');
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
