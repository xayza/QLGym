// Vòng 111: gói/đăng ký đời cũ biến thể toàn giác/vô hình/ngày legacy
// hiện đúng tên/ngày/trạng thái/nút thao tác thay vì id 0/mất nút.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function autofillPayAmount() {}
function manualBonusDays() { return 0; }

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
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }
function localText(date) {
  const p = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}`;
}
function legacyText(date) {
  const p = (n) => String(n).padStart(2, '0');
  return `${p(date.getDate())}-${p(date.getMonth() + 1)}-${date.getFullYear()}`;
}
const today = new Date();
const end = new Date(today); end.setDate(end.getDate() + 30);
const overlapEnd = new Date(today); overlapEnd.setDate(overlapEnd.getDate() + 10);
const queuedStart = new Date(today); queuedStart.setDate(queuedStart.getDate() + 11);

check('gói và đăng ký biến thể đời cũ', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    plans: [{
      id: '１', name: '\u200b', price_vnd: '３０００００',
      duration_months: '１', session_limit: '１０',
      is_active: 'true', version: '３',
    }, {
      id: '２', name: ' Ｇｏｉ ３ ', price_vnd: '８０００００',
      duration_months: '３', session_limit: null, is_active: 1, version: 1,
    }],
    promotions: [{
      id: '１', name: ' Ｋｈａｉ ｔｒｕｏｎｇ ', status: 'active',
      plan_id: '１', applies_to: 'all', benefit_type: 'discount_fixed',
      discount_value: 100000,
    }],
    members: [{ id: '１', full_name: 'Member111', code: 'HV111', has_previous_subscription: true }],
    subscriptions: [{
      id: '１', member_id: '１', plan_id: '１', promotion_id: '１',
      member_name: '\u200b', member_code: ' ＨＶ111 ',
      member_avatar: 'javascript:alert(1)', plan_name: '\u200b',
      promotion_name: '\u200b', status: ' Ａｃｔｉｖｅ ',
      start_date: legacyText(today), end_date: legacyText(end),
      sessions_total: '１０', sessions_used: '３', bonus_days_applied: '７',
    }, {
      id: '２', member_id: '１', plan_id: '２', promotion_id: null,
      renewed_from_id: '１', member_name: 'Member111', member_code: 'HV111',
      plan_name: 'Goi 3', promotion_name: null, status: ' Ｃｈａｎｇｅｄ ',
      start_date: legacyText(today), end_date: legacyText(end),
      sessions_total: null, sessions_used: 0, bonus_days_applied: 0,
    }],
    invoices: [{
      id: '９', member_id: '１', subscription_id: '１', debt_vnd: '１０００００',
    }],
  };
  const ICONS = { tag: '<svg></svg>', pause: '<svg></svg>' };
  function $(selector) {
    if (selector === '#modalForm') return global.__form;
    if (selector === '#subscriptionPreview') return global.__preview;
    if (!tables[selector]) tables[selector] = { innerHTML: '' };
    return tables[selector];
  }
  function toast(msg) { throw new Error('toast lỗi: ' + msg); }
  let modalTitle = '';
  let modalHtml = '';
  function openModal(title, html) { modalTitle = title; modalHtml = html; }
  function promotionBenefit() { return 'Giảm 100.000đ'; }
  function promotionAudienceLabel() { return 'mọi đăng ký'; }
  function promotionOptions() { return '<option value="">Không áp dụng</option>'; }

  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyBool[\s\S]*?\n\}/),
    grab(/function planIsActive[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const finiteNumber = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grabOptional(/function invoiceStatus\(value\) \{[^\n]+\}/),
    grabOptional(/function legacyDateText[\s\S]*?\n\}/),
    grabOptional(/function subscriptionStatus[\s\S]*?\n\}/),
    grabOptional(/function planDisplayName[\s\S]*?\n\}/),
    grab(/const statusText = [^\n]+/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grab(/function badge\(status\) \{[\s\S]*?\n\}/),
    grab(/function table\(el, headers, rows\) \{[\s\S]*?\n\}/),
    grab(/function avatarHtml[\s\S]*?\n\}/),
    grab(/function memberCell\(name[\s\S]*?\n\}/),
    grab(/function memberCellButton[\s\S]*?\n\}/),
    grab(/function initials\(name\) \{[\s\S]*?\n\}/),
    grab(/function renderPlans\(\) \{[\s\S]*?\n\}/),
    grab(/function renderSubscriptions\(\) \{[\s\S]*?\n\}/),
    grab(/function planOptions\(selected = ''\) \{[^\n]+\}/),
    grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
    grab(/function planOptionsWithAll[\s\S]*?\n\}/),
    grab(/function planForm\(plan = \{\}\) \{[\s\S]*?\n\}/),
    grab(/function normalizePlan\(data\) \{[^\n]+\}/),
    grab(/function editPlan\(id\) \{[^\n]+\}/),
    grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
    grab(/function subscriptionEndDate[\s\S]*?\n\}/),
    grab(/function promotionEnumKey[^\n]+/),
    grab(/function promotionBenefitType[^\n]+/),
    grab(/function updateSubscriptionPreview[\s\S]*?\n\}/),
    grab(/function subscriptionDebtInvoice[\s\S]*?\n\}/),
    grab(/function openPlanMembers[\s\S]*?\n\}/),
    grab(/function openPromotionUsage[\s\S]*?\n\}/),
  ].join('\n'));

  renderPlans();
  renderSubscriptions();
  const html = tables['#plansTable'].innerHTML + tables['#subscriptionsTable'].innerHTML;
  for (const text of [
    'Gói 1 tháng', 'openPlanMembers(1)', 'editPlan(1)', 'deletePlan(1)',
    'openMemberDetail(1)', 'renewSubscription(1)', 'changeSubscription(1)',
    'freezeSubscription(1)', 'transferSubscription(1)', 'cancelSubscription(1)',
    'Đang tập', `${localText(today)} → ${localText(end)}`, '3/10', '+7 ngày KM',
  ]) {
    if (!html.includes(text)) throw new Error(`bảng thiếu "${text}": ${html.slice(0, 1600)}`);
  }
  for (const bad of ['\u200b', 'Ａｃｔｉｖｅ', 'javascript:', '(0)', legacyText(today)]) {
    if (html.includes(bad)) throw new Error(`bảng còn nguyên văn biến thể "${bad}": ${html.slice(0, 1600)}`);
  }

  const options = planOptions('１') + planOptionsWithAll('１');
  if (!options.includes('value="1" selected') || !options.includes('1 tháng')) {
    throw new Error('plan options sai: ' + options);
  }
  editPlan(1);
  if (!modalHtml.includes('value="3"') || !modalHtml.includes('value="1"')
      || !modalHtml.includes('300000') || !modalHtml.includes('value="10"')) {
    throw new Error('form sửa gói sai: ' + modalHtml);
  }

  openPlanMembers(1);
  if (!modalTitle.includes('1 tháng') || !modalHtml.includes('renewSubscription(1)')
      || !modalHtml.includes(`${localText(today)} → ${localText(end)}`)) {
    throw new Error('hội viên dùng gói sai: ' + modalTitle + modalHtml);
  }
  openPromotionUsage(1);
  if (!modalTitle.includes('Khai truong') || !modalHtml.includes('Đang tập')
      || !modalHtml.includes(`${localText(today)} → ${localText(end)}`)) {
    throw new Error('lượt dùng khuyến mại sai: ' + modalTitle + modalHtml);
  }

  state.subscriptions[0].status = ' Ｃｈａｎｇｅｄ ';
  state.subscriptions[1].status = ' Ａｃｔｉｖｅ ';
  const debtInvoice = subscriptionDebtInvoice(2);
  if (!debtInvoice || String(debtInvoice.id) !== '９') {
    throw new Error('không tìm thấy nợ chuỗi đổi gói biến thể');
  }

  state.subscriptions = [{
    id: '１', member_id: '１', plan_id: '１', status: ' Ａｃｔｉｖｅ ',
    start_date: legacyText(today), end_date: legacyText(overlapEnd),
  }];
  global.__preview = { innerHTML: '' };
  global.__form = {
    elements: {
      member_id: { value: '1' }, plan_id: { value: '1' },
      promotion_id: { value: '', innerHTML: '' },
      start_date: { value: localText(today) },
    },
  };
  updateSubscriptionPreview();
  if (!global.__preview.innerHTML.includes(`Bắt đầu ${localText(queuedStart)}`)
      || !global.__preview.innerHTML.includes('300.000đ')) {
    throw new Error('preview xếp hàng sai: ' + global.__preview.innerHTML);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit111 plan subscription');
