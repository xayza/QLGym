// Vòng 46: ô tìm kiếm hội viên/ra vào lọc luôn state dùng chung toàn app:
// đang gõ tìm kiếm thì danh sách chọn hội viên (chuyển nhượng, PT, bán
// hàng, gắn mặt lạ), số đếm bộ lọc, nút Check-in/out và số người trong
// phòng lúc Đóng cửa đều chỉ thấy phần đã lọc. loadAll phải giữ state
// đầy đủ, kết quả tìm kiếm để riêng cho hai bảng. Kèm: nhãn nhật ký thao
// tác thiếu check_in/check_out/PT/sepay_unmatched nên hiện mã tiếng Anh.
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

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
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

(async () => {
  await check('loadAll giữ state đầy đủ, tìm kiếm để riêng', async () => {
    const state = { user: { role: 'staff' }, members: [], checkins: [], lastFaceEventId: 0, notifications: [] };
    global.$ = (sel) => {
      if (sel === '#memberSearch') return { value: 'nguyen' };
      if (sel === '#checkinSearch') return { value: 'xyz' };
      if (sel === '#reportForm') return { elements: { from: { value: '' }, to: { value: '' } } };
      return { value: '' };
    };
    const allMembers = [{ id: 1, full_name: 'Nguyễn A' }, { id: 2, full_name: 'Trần B' }];
    const foundMembers = [allMembers[0]];
    const allCheckins = [{ id: 11, member_id: 1, checkout_at: null }, { id: 12, member_id: 2, checkout_at: null }];
    async function api(path) {
      if (path === '/api/members') return allMembers;
      if (path.startsWith('/api/members?q=')) return foundMembers;
      if (path === '/api/checkins') return allCheckins;
      if (path.startsWith('/api/checkins?q=')) return [];
      if (path === '/api/device-info' || path.startsWith('/api/settings')) return {};
      if (path.startsWith('/api/reports')) return {};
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
    if (state.members.length !== 2) throw new Error('state.members bị lọc theo ô tìm kiếm: ' + state.members.length);
    if (!Array.isArray(state.memberSearchResults) || state.memberSearchResults.length !== 1) {
      throw new Error('không có kết quả tìm kiếm hội viên riêng: ' + JSON.stringify(state.memberSearchResults));
    }
    if (state.checkins.length !== 2) throw new Error('state.checkins bị lọc theo ô tìm kiếm: ' + state.checkins.length);
    if (!Array.isArray(state.checkinSearchResults) || state.checkinSearchResults.length !== 0) {
      throw new Error('không có kết quả tìm kiếm ra vào riêng: ' + JSON.stringify(state.checkinSearchResults));
    }
    // Lượt quét mặt (scanOnly) cũng không được lọc state.
    await loadAll(true);
    if (state.members.length !== 2 || state.checkins.length !== 2) {
      throw new Error('scanOnly lọc state: ' + state.members.length + '/' + state.checkins.length);
    }
  });

  await check('bảng hội viên/ra vào hiện kết quả tìm kiếm, đếm theo toàn bộ', async () => {
    const state = {
      user: { role: 'staff' }, memberFilter: 'all', checkinFilter: 'all',
      members: [
        { id: 1, full_name: 'Nguyễn A', code: 'HV0001', phone: '0901', status: 'active', debt_vnd: 0, face_seen: true, workout_days_total: 1 },
        { id: 2, full_name: 'Trần B', code: 'HV0002', phone: '0902', status: 'expired', debt_vnd: 0, face_seen: false, workout_days_total: 0 },
      ],
      checkins: [
        { id: 11, member_id: 1, member_name: 'Nguyễn A', member_code: 'HV0001', checkin_at: '2026-01-01 08:00:00', checkout_at: null, source: 'face' },
        { id: 12, member_id: 2, member_name: 'Trần B', member_code: 'HV0002', checkin_at: '2026-01-01 09:00:00', checkout_at: null, source: 'manual' },
      ],
    };
    state.memberSearchResults = [state.members[0]];
    state.checkinSearchResults = [state.checkins[1]];
    const tables = {};
    const buttons = {
      '#memberFilters button': ['all', 'active', 'expired'].map((f) => ({ dataset: { filter: f }, textContent: f, innerHTML: '' })),
      '#checkinFilters button': ['all', 'inside'].map((f) => ({ dataset: { filter: f }, textContent: f, innerHTML: '' })),
    };
    global.document = { querySelectorAll: (sel) => buttons[sel] || [] };
    global.$ = (sel) => sel;
    function table(sel, _cols, rows) { tables[sel] = rows.join(''); }
    const esc = (s) => String(s ?? '');
    const money = (v) => `${v}đ`;
    const ICONS = new Proxy({}, { get: () => '' });
    function memberCellButton(name) { return name; }
    function memberRemaining() { return ''; }
    function badge(s) { return s; }
    function localDateText() { return '2026-01-01'; }
    eval([
      grab(/function isInsideNow\(checkin\) \{[\s\S]*?\n\}/),
      grab(/function updateMemberFilterCounts\(\) \{[\s\S]*?\n\}/),
      grab(/function renderMembers\(\) \{[\s\S]*?\n\}/),
      grab(/function renderCheckins\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderMembers();
    if (!tables['#membersTable'].includes('Nguyễn A') || tables['#membersTable'].includes('Trần B')) {
      throw new Error('bảng hội viên không theo kết quả tìm kiếm');
    }
    const allBtn = buttons['#memberFilters button'][0];
    if (!allBtn.innerHTML.includes('>2<')) throw new Error('đếm Tất cả theo phần đã lọc: ' + allBtn.innerHTML);
    renderCheckins();
    if (!tables['#checkinsTable'].includes('Trần B') || tables['#checkinsTable'].includes('Nguyễn A')) {
      throw new Error('bảng ra vào không theo kết quả tìm kiếm');
    }
    const insideBtn = buttons['#checkinFilters button'][1];
    if (!insideBtn.innerHTML.includes('>2<')) throw new Error('đếm Đang trong phòng theo phần đã lọc: ' + insideBtn.innerHTML);
  });

  await check('nhãn nhật ký đủ mọi action', async () => {
    const block = grab(/const auditActionText = \{[\s\S]*?\n\};/);
    for (const action of ['check_in', 'check_out', 'create_trainer', 'delete_trainer',
      'create_pt_session', 'update_pt_session', 'sepay_unmatched']) {
      if (!new RegExp(`\\b${action}:`).test(block)) throw new Error('thiếu nhãn ' + action);
    }
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit46 search filter');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
