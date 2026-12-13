// Vòng 140: hồ sơ hội viên hiện chỉ số ngày tương lai/ngày rác đời cũ
// và lấy chúng làm mốc chênh lệch cân nặng của lần đo thật gần nhất.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

(async () => {
  try {
    const today = new Date();
    const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const future = new Date(today); future.setDate(future.getDate() + 30);
    const yesterday = new Date(today); yesterday.setDate(yesterday.getDate() - 1);
    const state = { token: 't', user: { role: 'admin' }, modalSeq: 0 };
    let memberDetailSeq = 0;
    let detailMember = null;
    const statusText = { active: 'Đang tập' };
    const ICONS = { tag: '<svg></svg>' };
    function badge(s) { return `<span>${esc(s)}</span>`; }
    function avatarHtml() { return '<span></span>'; }
    function memberRemaining() { return '10 ngày'; }
    function isInsideNow() { return false; }
    function localDateText() { return iso(today); }
    function toast(msg) { throw new Error('toast lỗi: ' + msg); }
    let modalHtml = '';
    function openModal(title, html) { modalHtml = html; }
    global.document = { querySelector: () => ({ classList: { add() {} } }) };
    async function api() {
      return {
        member: { id: 1, full_name: 'Nam', code: 'HV1', phone: '0901', status: 'active', face_status: 'Đã nhận', debt_vnd: 0 },
        subscriptions: [], invoices: [], checkins: [], payments: [],
        face_events: [], sales: [],
        measurements: [
          { measured_on: iso(today), weight_kg: 70 },
          { measured_on: iso(future), weight_kg: 80 },
          { measured_on: 'garbage', weight_kg: 90 },
          { measured_on: iso(yesterday), weight_kg: 69 },
        ],
        attendance: { total_days: 0, total_visits: 0, days_this_month: 0, current_streak_days: 0, dates: [] },
        open_checkin: null,
      };
    }
    const helpers = [
      'cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool',
      'legacyDateText', 'legacyDateTimeText', 'faceResult',
      'checkinSource', 'checkoutValue', 'invoiceDebt',
    ].map((n) => grab(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'))).join('\n')
      + '\n' + grab(/function legacyId\(value\) \{[^\n]+\}/)
      + '\n' + grab(/function invoiceStatus\(value\) \{[^\n]+\}/);
    eval([
      helpers,
      grab(/const legacyNumber = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/const finiteNumber = [^\n]+/),
      grab(/const money = [^\n]+/),
      grab(/const asObjectList = [^\n]+/),
      grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await openMemberDetail(1);
    const section = modalHtml.slice(modalHtml.indexOf('Chỉ số cơ thể'));
    if (section.includes('80kg') || section.includes('90kg')
        || section.includes(iso(future)) || section.includes('garbage')) {
      throw new Error('chỉ số tương lai/rác vẫn hiện trong hồ sơ: ' + section.slice(0, 400));
    }
    if (!section.includes('70kg (+1.0kg)') || !section.includes('69kg')) {
      throw new Error('chênh lệch cân nặng không so với lần đo thật trước: ' + section.slice(0, 400));
    }
  } catch (e) {
    failures.push(e.message);
  }
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit140_member_profile');
})();
