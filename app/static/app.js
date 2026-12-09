function storedText(key) { try { return localStorage.getItem(key) || ''; } catch { return ''; } }
function storedUser() { try { return JSON.parse(storedText('qlgym_user') || 'null'); } catch { return null; } }
const state = {
  token: storedText('qlgym_token'),
  user: storedUser(),
  page: 'dashboard',
  members: [],
  plans: [],
  promotions: [],
  subscriptions: [],
  invoices: [],
  payments: [],
  checkins: [],
  faceEvents: [],
  trainers: [],
  ptSessions: [],
  classes: [],
  products: [],
  sales: [],
  report: null,
  users: [],
  auditLogs: [],
  deviceInfo: null,
  dahahiSettings: null,
  memberFilter: 'all',
  checkinFilter: 'all',
  pendingFaceMemberId: null,
  lastFaceEventId: null,
  scanToastTimer: null,
  scanToastQueue: [],
  scanToastShowing: false,
  dbHealth: null,
};

const $ = (selector) => document.querySelector(selector);
let vietqrTimer = null;
let vietqrSeq = 0;
let toastHideTimer = null;
const money = (value) => { const n = Number(value || 0); return `${(Number.isFinite(n) ? n : 0).toLocaleString('vi-VN')}đ`; };
const statusText = { active: 'Đang tập', pending: 'Sắp bắt đầu', frozen: 'Đang bảo lưu', expired: 'Hết hạn', locked: 'Tạm khóa', trial: 'Tập thử', booked: 'Đã đặt chỗ', waitlist: 'Danh sách chờ', attended: 'Đã tham gia', scheduled: 'Đã hẹn', completed: 'Đã dạy', no_show: 'Vắng mặt', paid: 'Đã thanh toán', partial: 'Thanh toán một phần', unpaid: 'Chưa thanh toán', changed: 'Đã đổi gói', cancelled: 'Đã hủy' };
const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
const pageMeta = {
  dashboard: ['Tổng quan', 'Theo dõi nhanh tình hình hoạt động phòng tập hôm nay.'],
  members: ['Hội viên', 'Thêm, sửa, tìm kiếm và theo dõi trạng thái hội viên.'],
  plans: ['Gói tập', 'Quản lý giá, thời hạn và số buổi của từng gói.'],
  promotions: ['Khuyến mại', 'Set chương trình theo ngày, giảm giá hoặc tặng thêm ngày tập.'],
  subscriptions: ['Đăng ký gói', 'Đăng ký, gia hạn, đổi gói, bảo lưu và chuyển nhượng.'],
  payments: ['Thanh toán', 'Thu tiền VietQR/tiền mặt, theo dõi hóa đơn và công nợ.'],
  checkins: ['Điểm danh', 'Check-in/check-out tự động qua máy quét mặt và lịch sử ra vào.'],
  pt: ['PT & lịch tập', 'Huấn luyện viên, lịch hẹn và hoa hồng buổi dạy.'],
  classes: ['Lớp học', 'Lịch lớp, đặt chỗ và danh sách chờ khi lớp đầy.'],
  pos: ['Bán hàng', 'Bán nước, sản phẩm tại quầy và theo dõi tồn kho.'],
  reports: ['Báo cáo', 'Doanh thu, chi phí, lợi nhuận, giờ cao điểm và hội viên lâu chưa đến.'],
  users: ['Tài khoản', 'Phân quyền Admin, nhân viên, PT và nhật ký thao tác.'],
};

function toast(message, error = false) {
  const el = $('#toast');
  if (!el) return;
  el.textContent = message;
  el.className = `toast${error ? ' error' : ''}`;
  clearTimeout(toastHideTimer);
  toastHideTimer = setTimeout(() => el.classList.add('hidden'), 3400);
}

async function api(path, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new Error('Không kết nối được tới app. Kiểm tra cửa sổ chạy QLGym còn đang mở không, nếu đã đóng thì chạy lại python run.py rồi tải lại trang.');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Có lỗi xảy ra');
  return data;
}

function esc(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[char]));
}

const ICONS = {
  users: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
  activity: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
  scan: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><circle cx="12" cy="12" r="3"/></svg>',
  clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/></svg>',
  wallet: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12V7H5a2 2 0 0 1 0-4h14v4"/><path d="M3 5v14a2 2 0 0 0 2 2h16v-5"/><path d="M18 12a2 2 0 0 0 0 4h4v-4Z"/></svg>',
  trend: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/></svg>',
  bag: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><line x1="3" y1="6" x2="21" y2="6"/><path d="M16 10a4 4 0 0 1-8 0"/></svg>',
  undo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
  receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><line x1="8" y1="9" x2="16" y2="9"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="12" y2="17"/></svg>',
  chart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>',
  userPlus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" y1="8" x2="19" y2="14"/><line x1="22" y1="11" x2="16" y2="11"/></svg>',
  tag: '<svg class="inline-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".5" fill="currentColor"/></svg>',
  pause: '<svg class="inline-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="10" y1="15" x2="10" y2="9"/><line x1="14" y1="15" x2="14" y2="9"/></svg>',
  alert: '<svg class="inline-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>',
  calendar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
  box: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>',
};

function badge(status) {
  return `<span class="badge ${esc(status)}">${esc(statusText[status] || status)}</span>`;
}

function promotionBadge(status) {
  const text = { active: 'Đang chạy', upcoming: 'Sắp chạy', expired: 'Hết hạn', inactive: 'Tạm tắt' }[status] || status;
  const cls = status === 'active' ? 'active' : status === 'expired' ? 'expired' : 'partial';
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

function promotionBenefit(promotion) {
  if (promotion.benefit_type === 'discount_percent') return `Giảm ${promotion.discount_value}%`;
  if (promotion.benefit_type === 'discount_fixed') return `Giảm ${money(promotion.discount_value)}`;
  return `Tặng thêm ${promotion.bonus_days} ngày cho người mới`;
}

function fmtUtcToLocal(value) {
  const s = String(value || '').trim();
  if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(s)) return s;
  const d = new Date(`${s.replace(' ', 'T')}Z`);
  if (Number.isNaN(d.getTime())) return s;
  const [y, mo, da, hh, mi, ss] = s.split(/[- :]/).map(Number);
  if (d.getUTCFullYear() !== y || d.getUTCMonth() + 1 !== mo || d.getUTCDate() !== da || d.getUTCHours() !== hh || d.getUTCMinutes() !== mi || d.getUTCSeconds() !== ss) return s;
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function table(el, headers, rows) {
  if (!el) return;
  el.innerHTML = `<thead><tr>${headers.map((h) => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td class="empty-cell" colspan="${headers.length}">Chưa có dữ liệu hiển thị</td></tr>`}</tbody>`;
}

function avatarHtml(name, avatar, cls = 'member-avatar') {
  return `<span class="${cls}">${avatar ? `<img src="${esc(avatar)}" alt="" loading="lazy" decoding="async" />` : esc(initials(name || '?'))}</span>`;
}

function memberCell(name, code, avatar, extra = '') {
  return `<div class="member-cell">${avatarHtml(name, avatar)}<div><strong>${esc(name || '')}</strong><br><small>${esc(code || '')}${extra ? ` · ${esc(extra)}` : ''}</small></div></div>`;
}

function memberCellButton(name, code, avatar, extra, memberId) {
  return `<button type="button" class="member-link" title="Xem hồ sơ và ngày đi tập" onclick="openMemberDetail(${memberId})">${memberCell(name, code, avatar, extra)}</button>`;
}

function memberRemaining(member) {
  const sub = member.active_subscription;
  if (!sub) return member.status === 'trial' ? `Tập thử đến ${member.trial_until}` : 'Chưa có gói';
  if (sub.sessions_total) return `${sub.sessions_remaining}/${sub.sessions_total} buổi`;
  return `${sub.days_remaining}/${sub.total_days} ngày`;
}

function applyRoleVisibility() {
  const role = state.user?.role || 'staff';
  document.querySelectorAll('[data-role-only]').forEach((el) => {
    el.classList.toggle('hidden', el.dataset.roleOnly !== role);
  });
  document.querySelectorAll('[data-role-hide]').forEach((el) => {
    const blocked = el.dataset.roleHide.split(',').map((s) => s.trim());
    el.classList.toggle('hidden', blocked.includes(role));
  });
  const chip = $('#userAvatarChip');
  if (chip && state.user) {
    chip.textContent = initials(state.user.full_name || state.user.username || 'U');
  }
}

async function loadAll(scanOnly = false) {
  const isTrainer = state.user?.role === 'trainer';
  const isAdmin = state.user?.role === 'admin';
  if (scanOnly) {
    const [members, checkins, faceEvents, notifications] = await Promise.all([
      api(`/api/members?q=${encodeURIComponent($('#memberSearch')?.value || '')}`),
      api(`/api/checkins?q=${encodeURIComponent($('#checkinSearch')?.value || '')}`),
      api('/api/face-events'),
      api('/api/notifications').catch(() => state.notifications || []),
    ]);
    Object.assign(state, { members, checkins, faceEvents, notifications });
    if (state.lastFaceEventId === null) state.lastFaceEventId = faceEvents[0]?.id || 0;
    renderAll();
    return;
  }
  const [members, plans, promotions, subscriptions, invoices, payments, checkins, faceEvents, deviceInfo, notifications, vietqrSettings, dahahiSettings, trainers, ptSessions, users, auditLogs, classes, products, sales] = await Promise.all([
    api(`/api/members?q=${encodeURIComponent($('#memberSearch')?.value || '')}`),
    api('/api/plans'),
    api('/api/promotions'),
    api('/api/subscriptions'),
    isTrainer ? Promise.resolve([]) : api('/api/invoices'),
    isTrainer ? Promise.resolve([]) : api('/api/payments'),
    api(`/api/checkins?q=${encodeURIComponent($('#checkinSearch')?.value || '')}`),
    api('/api/face-events'),
    api('/api/device-info'),
    api('/api/notifications').catch(() => []),
    api('/api/settings/vietqr').catch(() => ({})),
    api('/api/settings/dahahi'),
    api('/api/trainers'),
    api('/api/pt-sessions'),
    isAdmin ? api('/api/users') : Promise.resolve([]),
    isAdmin ? api('/api/audit-logs') : Promise.resolve([]),
    api('/api/classes'),
    isTrainer ? Promise.resolve([]) : api('/api/products'),
    isTrainer ? Promise.resolve([]) : api('/api/sales'),
  ]);
  Object.assign(state, { members, plans, promotions, subscriptions, invoices, payments, checkins, faceEvents, deviceInfo, notifications, vietqrSettings, dahahiSettings, trainers, ptSessions, users, auditLogs, classes, products, sales });
  if (!isTrainer) state.report = await api('/api/reports').catch(() => state.report);
  if (isAdmin) state.dbHealth = await api('/api/data/health').catch(() => state.dbHealth);
  if (state.lastFaceEventId === null) state.lastFaceEventId = faceEvents[0]?.id || 0;
  renderAll();
}

async function renderDashboard() {
  const data = await api('/api/dashboard');
  const isTrainer = state.user?.role === 'trainer';
  const stats = [
    ['Đang tập', data.active_members, "setMemberFilter('active')", ICONS.users, `Tổng ${data.total_members || 0} hồ sơ · +${data.new_members_month || 0} tháng này`],
    ['Đang trong phòng', data.inside_now, "setCheckinFilter('inside')", ICONS.activity, data.inside_now > 0 ? 'Khách đang tập luyện' : 'Hiện phòng đang trống'],
    ['Lượt vào hôm nay', data.checkins_today, "setCheckinFilter('today')", ICONS.scan, `${data.frozen_members || 0} đang bảo lưu`],
    ['Sắp hết hạn (30 ngày)', data.expiring_soon.length, "showPage('subscriptions')", ICONS.clock, `${data.expired_members || 0} hội viên đã hết hạn`],
  ];
  if (!isTrainer) {
    stats.push(
      ['Doanh thu hôm nay', money(data.revenue_today_vnd), "showPage('payments')", ICONS.wallet, 'Đã trừ hoàn tiền hủy gói'],
      ['Doanh thu tháng này', money(data.revenue_month_vnd), "showPage('reports')", ICONS.trend, `Cả năm: ${money(data.revenue_year_vnd || 0)}`]
    );
  }
  $('#statGrid').innerHTML = stats.map(([label, value, action, icon, sub]) => `
    <article class="stat ${action ? 'clickable' : ''}" ${action ? `onclick="${action}"` : ''}>
      <div class="stat-top"><span>${label}</span><div class="stat-icon" aria-hidden="true">${icon}</div></div>
      <strong>${value}</strong>
      <small class="stat-sub">${esc(sub)}</small>
    </article>`).join('');

  $('#expiringList').innerHTML = data.expiring_soon.length
    ? data.expiring_soon.slice(0, 6).map((item) => `
      <div class="list-item">
        ${memberCellButton(item.member_name, item.member_code, item.member_avatar, `${item.plan_name} · ${item.reminder_tier}`, item.member_id)}
        <div class="actions">
          <span class="badge ${item.days_remaining <= 3 ? 'expired' : 'partial'}">Hết ${esc(item.end_date)}${item.bonus_days_applied ? ` (+${item.bonus_days_applied}d KM)` : ''}</span>
          <button class="secondary small-btn" onclick="openMemberDetail(${item.member_id})">Hồ sơ</button>
          <button class="primary small-btn" onclick="renewSubscription(${item.id})">Gia hạn</button>
        </div>
      </div>`).join('')
    : '<p class="empty-state">Không có gói tập nào sắp hết hạn trong 30 ngày tới.</p>';

  const insideEl = $('#insideNowList');
  if (insideEl) {
    const openCheckins = state.checkins.filter((c) => !c.checkout_at);
    const recentToday = state.checkins.filter((c) => String(c.checkin_at).slice(0, 10) === localDateText(new Date())).slice(0, 5);
    if (openCheckins.length) {
      insideEl.innerHTML = openCheckins.slice(0, 6).map((c) => `
        <div class="list-item">
          ${memberCellButton(c.member_name, c.member_code, c.member_avatar, `${c.plan_name || 'Tập thử'} · Vào lúc ${String(c.checkin_at).slice(11, 16)}`, c.member_id)}
          <div class="actions">
            <span class="badge active">${c.source === 'face' ? 'Quét mặt' : 'Thủ công'}</span>
            <button class="primary small-btn" onclick="checkout(${c.id})">Check-out</button>
          </div>
        </div>`).join('');
    } else if (recentToday.length) {
      insideEl.innerHTML = recentToday.map((c) => `
        <div class="list-item">
          ${memberCellButton(c.member_name, c.member_code, c.member_avatar, `Vào ${String(c.checkin_at).slice(11, 16)} → Ra ${String(c.checkout_at || '').slice(11, 16)}`, c.member_id)}
          <span class="badge frozen">Đã về</span>
        </div>`).join('');
    } else {
      insideEl.innerHTML = '<p class="empty-state">Chưa có hội viên nào check-in trong phòng hôm nay.</p>';
    }
  }

  const popularEl = $('#popularPlansList');
  if (popularEl) {
    const popular = data.popular_plans || [];
    const maxTotal = Math.max(...popular.map((p) => Number(p.total || 0)), 1);
    popularEl.innerHTML = popular.length
      ? popular.map((p) => `
        <div class="list-item" style="cursor:pointer" onclick="openPlanMembers(${p.id})">
          <div><strong>Gói ${esc(p.name)}</strong><br><small class="text-muted">${p.total} lượt đăng ký</small></div>
          <div class="plan-bar-wrap"><div class="plan-bar-fill" style="width:${Math.max(Math.round((Number(p.total || 0) / maxTotal) * 100), p.total ? 10 : 0)}%"></div></div>
          <span class="badge active">${p.total} HV</span>
        </div>`).join('')
      : '<p class="empty-state">Chưa có dữ liệu gói tập.</p>';
  }

  const highlightsEl = $('#dashboardHighlights');
  if (highlightsEl) {
    const cards = [];
    (data.active_promotions || []).slice(0, 3).forEach((p) => {
      cards.push(`<div class="list-item"><div class="item-lead"><span class="mini-icon promo">${ICONS.tag}</span><div><strong>${esc(p.name)}</strong><br><small class="text-muted">${esc(promotionBenefit(p))} · đến ${esc(p.end_date)}</small></div></div><button class="primary small-btn" onclick="newSubscription('', '', ${p.id})">Áp dụng</button></div>`);
    });
    (data.birthdays || []).slice(0, 3).forEach((b) => {
      cards.push(`<div class="list-item">${memberCellButton(b.full_name, b.code, b.avatar_path, b.in_days === 0 ? 'Sinh nhật hôm nay' : `Sinh nhật sau ${b.in_days} ngày (${b.birthday})`, b.id)}<button class="secondary small-btn" onclick="openMemberDetail(${b.id})">Hồ sơ</button></div>`);
    });
    (data.trials || []).slice(0, 2).forEach((t) => {
      cards.push(`<div class="list-item">${memberCellButton(t.full_name, t.code, t.avatar_path, `Tập thử đến ${t.trial_until}`, t.id)}<button class="primary small-btn" onclick="newSubscription(${t.id})">Chốt gói</button></div>`);
    });
    if (!isTrainer) {
      (data.low_stock_products || []).slice(0, 2).forEach((prod) => {
        cards.push(`<div class="list-item"><div class="item-lead"><span class="mini-icon warn">${ICONS.box}</span><div><strong>${esc(prod.name)}</strong><br><small class="text-danger">Tồn kho còn ${prod.stock}</small></div></div><button class="secondary small-btn" onclick="showPage('pos')">Nhập thêm</button></div>`);
      });
    }
    highlightsEl.innerHTML = cards.length ? cards.join('') : '<p class="empty-state">Mọi thứ đều ổn định — không có cảnh báo tồn kho hay việc tồn đọng.</p>';
  }
}

function updateMemberFilterCounts() {
  const counts = {
    all: state.members.length,
    active: state.members.filter((m) => m.status === 'active').length,
    expired: state.members.filter((m) => m.status === 'expired').length,
    locked: state.members.filter((m) => m.status === 'locked').length,
    frozen: state.members.filter((m) => m.status === 'frozen').length,
    pending: state.members.filter((m) => m.status === 'pending').length,
    debt: state.members.filter((m) => Number(m.debt_vnd || 0) > 0).length,
    face_pending: state.members.filter((m) => !m.face_seen).length,
    face_seen: state.members.filter((m) => Boolean(m.face_seen)).length,
    trial: state.members.filter((m) => m.status === 'trial').length,
  };
  document.querySelectorAll('#memberFilters button').forEach((btn) => {
    const key = btn.dataset.filter;
    if (!btn.dataset.label) btn.dataset.label = btn.textContent.trim();
    const n = counts[key] ?? 0;
    btn.innerHTML = `${esc(btn.dataset.label)} <span class="filter-count">${n}</span>`;
  });
}

function renderMembers() {
  updateMemberFilterCounts();
  const members = state.members.filter((m) => {
    if (state.memberFilter === 'debt') return Number(m.debt_vnd || 0) > 0;
    if (state.memberFilter === 'face_pending') return !m.face_seen;
    if (state.memberFilter === 'face_seen') return Boolean(m.face_seen);
    if (state.memberFilter === 'all') return true;
    return m.status === state.memberFilter;
  });
  table($('#membersTable'), ['Hội viên', 'Điện thoại', 'Gói & Ưu đãi', 'Thời hạn gói', 'Đi tập', 'Công nợ', 'Trạng thái', 'Thao tác'], members.map((m) => `
    <tr>
      <td>${memberCellButton(m.full_name, m.code, m.avatar_path, `Mặt: ${m.face_code || m.code} · ${m.face_status || 'Chờ quét mặt'}`, m.id)}</td>
      <td><strong>${esc(m.phone)}</strong>${m.email ? `<br><small class="text-muted">${esc(m.email)}</small>` : ''}</td>
      <td>${m.active_subscription ? `<strong>${esc(m.active_subscription.plan_name)}</strong>` : '<span class="text-muted">Chưa có gói</span>'}${m.active_subscription?.promotion_name ? `<br><small class="text-muted">${ICONS.tag} ${esc(m.active_subscription.promotion_name)}${m.active_subscription.bonus_days_applied ? ` (+${m.active_subscription.bonus_days_applied} ngày)` : ''}</small>` : ''}</td>
      <td><strong>${esc(memberRemaining(m))}</strong>${m.active_subscription ? `<br><small class="text-muted">${esc(m.active_subscription.start_date)} → ${esc(m.active_subscription.end_date)}</small>` : ''}</td>
      <td>${m.workout_days_total || 0} ngày<br><small class="text-muted">${m.last_checkin_at ? `Cuối: ${esc(String(m.last_checkin_at).slice(0, 10))}` : 'Chưa đi tập'}</small></td>
      <td><span class="${Number(m.debt_vnd || 0) > 0 ? 'text-danger' : 'text-muted'}">${money(m.debt_vnd || 0)}</span></td>
      <td>${badge(m.status)}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${m.id})">Hồ sơ</button><button class="secondary small-btn" onclick="newSubscription(${m.id})">Đăng ký</button>${state.user?.role === 'trainer' ? '' : `<button class="secondary small-btn" onclick="quickPayMember(${m.id})">Thu tiền</button>`}<button class="secondary small-btn" onclick="quickCheckinMember(${m.id})">${state.checkins.some((c) => c.member_id === m.id && !c.checkout_at) ? 'Check-out' : 'Check-in'}</button><button class="secondary small-btn" onclick="editMember(${m.id})">Sửa</button><button class="danger small-btn" onclick="deleteMember(${m.id})">Xóa</button></div></td>
    </tr>`));
}

function renderPlans() {
  table($('#plansTable'), ['Gói tập', 'Đơn giá', 'Thời hạn', 'Giới hạn buổi', 'Trạng thái', 'Thao tác'], state.plans.map((p) => `
    <tr>
      <td><strong>Gói ${esc(p.name)}</strong></td>
      <td><strong>${money(p.price_vnd)}</strong></td>
      <td>${p.duration_months} tháng</td>
      <td>${p.session_limit ? `${p.session_limit} buổi` : 'Không giới hạn'}</td>
      <td>${p.is_active === 0 ? '<span class="badge locked">Ngưng bán</span>' : '<span class="badge active">Đang mở bán</span>'}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openPlanMembers(${p.id})">Hội viên</button><button class="secondary small-btn" onclick="editPlan(${p.id})">Sửa</button><button class="danger small-btn" onclick="deletePlan(${p.id})">Xóa</button></div></td>
    </tr>`));
}

function renderPromotions() {
  table($('#promotionsTable'), ['Chương trình', 'Thời gian áp dụng', 'Gói áp dụng', 'Mức ưu đãi', 'Đối tượng', 'Trạng thái', 'Thao tác'], state.promotions.map((p) => `
    <tr>
      <td><strong>${esc(p.name)}</strong></td>
      <td>${esc(p.start_date)} → ${esc(p.end_date)}</td>
      <td>${esc(p.plan_name || 'Tất cả gói')}</td>
      <td><strong>${esc(promotionBenefit(p))}</strong></td>
      <td>${esc(promotionAudienceLabel(p))}</td>
      <td>${promotionBadge(p.status)}</td>
      <td><div class="actions">${p.status === 'active' ? `<button class="primary small-btn" onclick="newSubscription('', '', ${p.id})">Đăng ký</button>` : ''}<button class="secondary small-btn" onclick="openPromotionUsage(${p.id})">Lượt dùng</button><button class="secondary small-btn" onclick="editPromotion(${p.id})">Sửa</button><button class="danger small-btn" onclick="deletePromotion(${p.id})">Xóa</button></div></td>
    </tr>`));
}

function renderSubscriptions() {
  table($('#subscriptionsTable'), ['Hội viên', 'Gói tập', 'Thời hạn hợp đồng', 'Số buổi', 'Khuyến mại', 'Trạng thái', 'Thao tác'], state.subscriptions.map((s) => `
    <tr>
      <td>${memberCellButton(s.member_name, s.member_code, s.member_avatar, '', s.member_id)}</td>
      <td><strong>${esc(s.plan_name)}</strong></td>
      <td>${esc(s.start_date)} → ${esc(s.end_date)}${s.frozen_until && s.frozen_until >= localDateText(new Date()) ? `<br><small class="text-muted">${ICONS.pause} Bảo lưu đến ${esc(s.frozen_until)}</small>` : ''}</td>
      <td>${s.sessions_total ? `${s.sessions_used}/${s.sessions_total}` : 'Không giới hạn'}</td>
      <td>${s.promotion_name ? `${ICONS.tag} ${esc(s.promotion_name)}` : '<span class="text-muted">—</span>'}${s.bonus_days_applied ? `<br><small class="text-muted">+${s.bonus_days_applied} ngày KM</small>` : ''}</td>
      <td>${badge(s.frozen_until && s.frozen_until >= localDateText(new Date()) ? 'frozen' : s.status)}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${s.member_id})">Hồ sơ</button>${state.user?.role === 'trainer' ? '' : `<button class="secondary small-btn" onclick="quickPaySubscription(${s.id})">Thu tiền</button>`}<button class="secondary small-btn" onclick="quickCheckinMember(${s.member_id})">Check-in/out</button><button class="secondary small-btn" onclick="renewSubscription(${s.id})">Gia hạn</button><button class="secondary small-btn" onclick="changeSubscription(${s.id})">Đổi gói</button>${s.status === 'active' ? (s.frozen_until && s.frozen_until >= localDateText(new Date()) ? `<button class="secondary small-btn" onclick="resumeSubscription(${s.id})">Mở bảo lưu</button>` : `<button class="secondary small-btn" onclick="freezeSubscription(${s.id})">Bảo lưu</button>`) + `<button class="secondary small-btn" onclick="transferSubscription(${s.id})">Chuyển nhượng</button><button class="danger small-btn" onclick="cancelSubscription(${s.id})">Hủy gói</button>` : ''}</div></td>
    </tr>`));
}

function renderPayments() {
  const activeInvoices = state.invoices.filter((i) => i.status !== 'cancelled');
  const totalPaid = activeInvoices.reduce((acc, i) => acc + Number(i.paid_vnd || 0), 0);
  const totalDebt = activeInvoices.reduce((acc, i) => acc + Number(i.debt_vnd || 0), 0);
  const debtCount = activeInvoices.filter((i) => Number(i.debt_vnd || 0) > 0).length;
  const strip = $('#paymentSummaryStrip');
  if (strip) {
    strip.innerHTML = `
      <span class="summary-pill paid">Đã thu: <strong>${money(totalPaid)}</strong></span>
      <span class="summary-pill debt">Tổng công nợ: <strong>${money(totalDebt)}</strong></span>
      <span class="summary-pill">Hóa đơn còn nợ: <strong>${debtCount}</strong></span>`;
  }
  table($('#invoicesTable'), ['Mã HĐ', 'Hội viên', 'Gói tập', 'Tổng', 'Giảm', 'Đã thu', 'Công nợ', 'Trạng thái', 'Thao tác'], state.invoices.map((i) => `
    <tr>
      <td><strong>${esc(i.code || '')}</strong></td>
      <td>${memberCellButton(i.member_name, i.member_code, i.member_avatar, '', i.member_id)}</td>
      <td>${esc(i.plan_name || '')}${i.promotion_name ? `<br><small class="text-muted">${ICONS.tag} ${esc(i.promotion_name)}</small>` : ''}</td>
      <td>${money(i.total_vnd)}</td>
      <td>${i.discount_vnd ? money(i.discount_vnd) : '<span class="text-muted">0đ</span>'}</td>
      <td><strong>${money(i.paid_vnd)}</strong></td>
      <td><span class="${i.debt_vnd > 0 ? 'text-danger' : 'text-muted'}">${money(i.debt_vnd)}</span>${i.due_date && i.debt_vnd > 0 ? `<br><small class="text-muted">Hạn thu ${esc(i.due_date)}</small>` : ''}</td>
      <td>${badge(i.status)}${i.overdue ? ' <span class="badge expired">Quá hạn</span>' : ''}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${i.member_id})">Hồ sơ</button>${i.status === 'cancelled' ? '' : `<button class="secondary small-btn" onclick="printReceipt(${i.id})">In biên nhận</button>`}${i.debt_vnd > 0 ? `<button class="primary small-btn" onclick="newPayment(${i.id})">Thu tiền</button>` : ''}</div></td>
    </tr>`));
  table($('#paymentsTable'), ['Hội viên', 'Số tiền thu', 'Phương thức', 'Thời gian thanh toán', 'Thao tác'], state.payments.map((p) => `
    <tr>
      <td>${memberCellButton(p.member_name, p.member_code, p.member_avatar, '', p.member_id)}</td>
      <td><strong>${money(p.amount_vnd)}</strong></td>
      <td><span class="badge ${p.method === 'cash' ? 'active' : 'frozen'}">${p.method === 'cash' ? 'Tiền mặt' : 'Chuyển khoản'}</span></td>
      <td>${esc(fmtUtcToLocal(p.paid_at))}</td>
      <td><button class="secondary small-btn" onclick="openMemberDetail(${p.member_id})">Hồ sơ</button></td>
    </tr>`));
}

function renderCheckins() {
  const todayText = localDateText(new Date());
  const counts = {
    all: state.checkins.length,
    today: state.checkins.filter((c) => String(c.checkin_at).slice(0, 10) === todayText).length,
    inside: state.checkins.filter((c) => !c.checkout_at).length,
    face: state.checkins.filter((c) => c.source === 'face').length,
    manual: state.checkins.filter((c) => c.source !== 'face').length,
  };
  document.querySelectorAll('#checkinFilters button').forEach((btn) => {
    const key = btn.dataset.filter;
    if (!btn.dataset.label) btn.dataset.label = btn.textContent.trim();
    btn.innerHTML = `${esc(btn.dataset.label)} <span class="filter-count">${counts[key] ?? 0}</span>`;
  });
  const checkins = state.checkins.filter((c) => {
    if (state.checkinFilter === 'today') return String(c.checkin_at).slice(0, 10) === todayText;
    if (state.checkinFilter === 'inside') return !c.checkout_at;
    if (state.checkinFilter === 'face') return c.source === 'face';
    if (state.checkinFilter === 'manual') return c.source !== 'face';
    return true;
  });
  table($('#checkinsTable'), ['Hội viên', 'Gói tập', 'Giờ vào', 'Giờ ra', 'Nguồn ghi nhận', 'Thao tác'], checkins.map((c) => `
    <tr>
      <td>${memberCellButton(c.member_name, c.member_code, c.member_avatar, 'Xem lịch đi tập', c.member_id)}</td>
      <td>${esc(c.plan_name || 'Tập thử')}</td>
      <td>${esc(c.checkin_at)}</td>
      <td>${c.checkout_at ? esc(c.checkout_at) : '<span class="badge active">Đang trong phòng</span>'}</td>
      <td><span class="badge ${c.source === 'face' ? 'frozen' : 'partial'}">${c.source === 'face' ? 'Quét mặt' : 'Thủ công'}</span></td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${c.member_id})">Hồ sơ</button>${c.checkout_at ? '' : `<button class="primary small-btn" onclick="checkout(${c.id})">Check-out</button>`}</div></td>
    </tr>`));
}

function initials(name) {
  const parts = String(name || '?').trim().split(/\s+/).filter(Boolean).slice(-2); return (parts.length ? parts.map((part) => Array.from(part)[0]).join('') : '?').toUpperCase();
}

function faceEventImage(event) {
  try {
    const raw = JSON.parse(event.raw_payload || '{}');
    return raw.attenImage || raw.image || raw.image_url || raw.photo || raw.photo_url || raw.face_image || '';
  } catch { return ''; }
}

function dismissScanToast() {
  const el = $('#scanToast');
  clearTimeout(state.scanToastTimer);
  if (el) el.classList.add('hidden');
  state.scanToastShowing = false;
  const next = state.scanToastQueue.shift();
  if (next) showScanToast(next, 5500);
}

function workoutDurationText(inAt, outAt) {
  if (!inAt || !outAt) return '—';
  const t1 = new Date(String(inAt).replace(' ', 'T')).getTime();
  const t2 = new Date(String(outAt).replace(' ', 'T')).getTime();
  if (!Number.isFinite(t1) || !Number.isFinite(t2) || t2 < t1) return '—';
  const mins = Math.round((t2 - t1) / 60000);
  if (mins < 1) return 'Dưới 1 phút';
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h > 0 ? (m > 0 ? `${h} giờ ${m} phút` : `${h} giờ`) : `${m} phút`;
}

function showScanToast(event, durationMs = 7000) {
  const el = $('#scanToast');
  if (!el) return;
  const member = state.members.find((m) => m.id === event.member_id || m.code === event.member_code);
  const isCheckout = event.result === 'checkout';
  const accepted = event.result !== 'rejected';
  const tone = isCheckout ? 'checkout' : (accepted ? 'accepted' : 'rejected');
  const titleText = isCheckout
    ? 'Xác thực Check-out thành công'
    : event.result === 'duplicate'
      ? 'Xác thực thành công · Vừa điểm danh'
      : accepted
        ? 'Xác thực Check-in thành công'
        : (member ? 'Từ chối Check-in' : 'Chưa nhận diện được hội viên');
  const resultDetail = isCheckout
    ? 'Hợp lệ · Đã ghi nhận ra về'
    : event.result === 'duplicate'
      ? 'Hợp lệ · Đã ghi nhận vào phòng trước đó'
      : accepted
        ? 'Hợp lệ · Mời vào phòng tập'
        : (event.reason || (member ? 'Gói tập hết hạn hoặc tạm khóa' : 'Khuôn mặt chưa đăng ký trong hệ thống'));
  const statusSvg = isCheckout
    ? '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>'
    : accepted
      ? '<svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'
      : '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

  const sub = member?.active_subscription;
  const scanImage = faceEventImage(event);
  const profileImage = member?.avatar_path || event.member_avatar || '';
  const hasTwoPhotos = Boolean(scanImage && profileImage && scanImage !== profileImage);
  const singlePhoto = scanImage || profileImage;
  const displayName = member?.full_name || event.member_name || 'Khách lạ chưa đăng ký';
  const displayCode = member?.code || event.member_code || event.external_member_id || '—';
  const rawTime = String(event.occurred_at || '');
  const timeStr = rawTime.slice(11, 19) || new Date().toLocaleTimeString('vi-VN');
  const datePart = rawTime.slice(0, 10) || localDateText(new Date());
  const dateVN = datePart.includes('-') ? datePart.split('-').reverse().join('/') : datePart;
  const sourceLabel = event.source === 'manual' ? 'Điểm danh tại quầy' : 'Quét khuôn mặt';
  const debt = Number(member?.debt_vnd || 0);
  const isTrainer = state.user?.role === 'trainer';
  const queuedCount = state.scanToastQueue.length;

  const matchedCheckin = isCheckout
    ? ((event.checkin_at && event.checkout_at)
      ? event
      : (state.checkins || []).find((c) => (c.member_id === member?.id || c.member_code === displayCode) && Boolean(c.checkout_at)))
    : (state.checkins || []).find((c) => (c.member_id === member?.id || c.member_code === displayCode) && !c.checkout_at);
  const inTimeStr = matchedCheckin?.checkin_at ? String(matchedCheckin.checkin_at).slice(11, 19) : timeStr;
  const outTimeStr = matchedCheckin?.checkout_at ? String(matchedCheckin.checkout_at).slice(11, 19) : timeStr;
  const durationLabel = isCheckout && matchedCheckin ? workoutDurationText(matchedCheckin.checkin_at, matchedCheckin.checkout_at || event.occurred_at) : '';

  const photoBlockHtml = hasTwoPhotos
    ? `<div class="scan-photo-compare">
        <div class="scan-photo-item">
          <div class="scan-portrait ${tone}"><img src="${esc(scanImage)}" alt="" /></div>
          <small>Ảnh vừa quét</small>
        </div>
        <div class="scan-photo-item">
          <div class="scan-portrait"><img src="${esc(profileImage)}" alt="" /></div>
          <small>Ảnh hồ sơ</small>
        </div>
      </div>`
    : `<div class="scan-photo-single">
        <div class="scan-portrait large ${tone}">
          ${singlePhoto ? `<img src="${esc(singlePhoto)}" alt="" />` : `<span>${esc(initials(displayName))}</span>`}
        </div>
      </div>`;

  const openSession = !isCheckout && member ? (state.checkins || []).find((c) => c.member_id === member.id && !c.checkout_at) : null;
  const actionsHtml = member
    ? `<button type="button" class="secondary" onclick="dismissScanToast(); openMemberDetail(${member.id})">Xem hồ sơ</button>${event.result === 'duplicate' && openSession ? `<button type="button" class="secondary" onclick="dismissScanToast(); checkout(${openSession.id})">Check-out ngay</button>` : ''}${!accepted ? `<button type="button" class="primary" onclick="dismissScanToast(); newSubscription(${member.id})">Gia hạn gói</button>` : ''}${!isTrainer && debt > 0 ? `<button type="button" class="primary" onclick="dismissScanToast(); quickPayMember(${member.id})">Thu nợ</button>` : ''}`
    : `<button type="button" class="primary" onclick="dismissScanToast(); newMemberFromFace(${event.id})">Đăng ký HV mới</button><button type="button" class="secondary" onclick="dismissScanToast(); showPage('checkins')">Gắn HV cũ</button>`;

  el.className = `scan-toast ${tone}`;
  el.innerHTML = `
    <div class="scan-receipt-card" onclick="event.stopPropagation()">
      <div class="scan-receipt-hero ${tone}">
        <div class="scan-hero-top">
          <span>${queuedCount > 0 ? `<span class="badge frozen">+${queuedCount} lượt tiếp</span>` : ''}</span>
          <button type="button" class="icon scan-close-x" onclick="dismissScanToast()" aria-label="Đóng">
            <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        </div>
        <div class="scan-check-circle ${tone}">${statusSvg}</div>
        <h3 class="scan-hero-title">${esc(titleText)}</h3>
        <div class="scan-hero-time">${esc(timeStr)} · ${esc(dateVN)} · ${esc(sourceLabel)}</div>
      </div>

      <div class="scan-receipt-member">
        ${photoBlockHtml}
        <div class="scan-member-name">${esc(displayName)}</div>
        <div class="scan-member-sub">
          ${member ? `<span>Mã HV: <strong>${esc(member.code)}</strong></span><span>·</span><span>SĐT: <strong>${esc(member.phone)}</strong></span>${isCheckout ? '<span class="badge frozen">Đã ra về</span>' : badge(member.status)}` : `<span>Mã máy quét: <strong>${esc(displayCode)}</strong></span><span class="badge expired">Chưa đăng ký</span>`}
        </div>
      </div>

      <div class="scan-receipt-divider"></div>

      <div class="scan-receipt-rows">
        <div class="scan-receipt-row">
          <span>Kết quả xác thực</span>
          <strong class="${isCheckout ? 'val-out' : (accepted ? 'val-ok' : 'val-err')}">${esc(resultDetail)}</strong>
        </div>
        ${isCheckout ? `
        <div class="scan-receipt-row">
          <span>Giờ vào — Giờ ra</span>
          <strong>${esc(inTimeStr)} → ${esc(outTimeStr)}</strong>
        </div>
        <div class="scan-receipt-row">
          <span>Thời gian buổi tập</span>
          <strong>${esc(durationLabel || '—')}</strong>
        </div>` : (accepted && member ? `
        <div class="scan-receipt-row">
          <span>Giờ vào phòng</span>
          <strong>${esc(inTimeStr)}</strong>
        </div>` : '')}
        <div class="scan-receipt-row">
          <span>Gói tập</span>
          <strong>${sub ? `Gói ${esc(sub.plan_name)}` : (member?.status === 'trial' ? 'Tập thử' : 'Chưa có gói hợp lệ')}</strong>
        </div>
        <div class="scan-receipt-row">
          <span>Thời hạn còn lại</span>
          <strong>${sub ? `${esc(memberRemaining(member))} (đến ${esc(sub.end_date)})` : (member?.status === 'trial' ? `Đến ${esc(member.trial_until)}` : '—')}</strong>
        </div>
        ${member ? `
        <div class="scan-receipt-row">
          <span>Tổng số ngày đã tập</span>
          <strong>${member.workout_days_total || 0} ngày</strong>
        </div>` : ''}
        ${!isTrainer && member ? `
        <div class="scan-receipt-row ${debt > 0 ? 'row-debt' : ''}">
          <span>Công nợ hóa đơn</span>
          <strong class="${debt > 0 ? 'val-err' : ''}">${debt > 0 ? `Còn nợ ${money(debt)}` : 'Đã thanh toán đủ (0đ)'}</strong>
        </div>` : ''}
      </div>

      <div class="scan-receipt-foot">
        ${actionsHtml}
        <button type="button" class="${accepted && !(debt > 0 && !isTrainer) ? 'primary' : 'secondary'}" onclick="dismissScanToast()">${queuedCount > 0 ? `Tiếp theo (${queuedCount})` : 'Đóng'}</button>
      </div>
      <div class="scan-progress-track"><div class="scan-progress-bar ${tone}" style="animation-duration:${durationMs}ms"></div></div>
    </div>`;

  el.onclick = () => dismissScanToast();
  const cardEl = el.querySelector('.scan-receipt-card');
  const barEl = el.querySelector('.scan-progress-bar');
  const startTimer = (ms) => {
    clearTimeout(state.scanToastTimer);
    state.scanToastTimer = setTimeout(() => {
      el.classList.add('hidden');
      state.scanToastShowing = false;
      const next = state.scanToastQueue.shift();
      if (next) showScanToast(next, 5500);
    }, ms);
  };
  if (cardEl) {
    cardEl.onmouseenter = () => {
      clearTimeout(state.scanToastTimer);
      if (barEl) barEl.style.animationPlayState = 'paused';
    };
    cardEl.onmouseleave = () => {
      if (barEl) barEl.style.animationPlayState = 'running';
      startTimer(3500);
    };
  }
  state.scanToastShowing = true;
  startTimer(durationMs);
}

function trimScanToastQueue(queue) {
  // Cap 5 toast chờ, nhưng không nuốt thông báo rejected (hết hạn/bảo lưu/
  // tạm khóa — lễ tân cần thấy): cắt lượt thường cũ nhất trước, chỉ cắt
  // rejected khi hàng đợi toàn rejected.
  while (queue.length > 5) {
    const idx = queue.findIndex((event) => event.result !== 'rejected');
    queue.splice(idx >= 0 ? idx : 0, 1);
  }
}

let pollFaceInFlight = false;
async function pollFaceEvents() {
  if (!state.token || pollFaceInFlight) return;
  pollFaceInFlight = true;
  try { await pollFaceEventsOnce(); } finally { pollFaceInFlight = false; }
}
async function pollFaceEventsOnce() {
  const endpoint = state.lastFaceEventId !== null ? `/api/face-events?since_id=${state.lastFaceEventId}` : '/api/face-events';
  const events = await api(endpoint);
  if (!events.length) return;
  if (state.lastFaceEventId === null) {
    state.lastFaceEventId = events[0].id;
    return;
  }
  const fresh = events.filter((e) => e.id > state.lastFaceEventId).sort((a, b) => a.id - b.id);
  if (!fresh.length) return;
  const latest = fresh[fresh.length - 1];
  state.lastFaceEventId = latest.id;
  if (state.pendingFaceMemberId && !latest.member_id && latest.external_member_id) {
    await api(`/api/members/${state.pendingFaceMemberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: latest.external_member_id }) }).catch(() => null);
    toast('Đã nhận mặt và tự gắn mã máy quét cho hội viên');
    state.pendingFaceMemberId = null;
    closeModal();
  }
  await loadAll(true);
  fresh.forEach((event) => state.scanToastQueue.push(event));
  trimScanToastQueue(state.scanToastQueue);
  if (!state.scanToastShowing) {
    const first = state.scanToastQueue.shift();
    if (first) showScanToast(first);
  }
  if (state.pendingFaceMemberId && latest.member_id === state.pendingFaceMemberId && latest.result !== 'rejected') {
    toast('Đã nhận mặt hội viên, từ giờ quét là app tự điểm danh');
    state.pendingFaceMemberId = null;
    closeModal();
  }
}

function renderKiosk() {
  const info = $('#deviceInfo');
  if (info) {
    const url = state.deviceInfo?.webhook_urls?.[0] || '';
    info.textContent = url ? `Webhook LAN nhận sự kiện máy quét: ${url}` : '';
  }
  const form = $('#dahahiForm');
  const settings = state.dahahiSettings;
  if (form && settings && !form.dataset.dirty) {
    form.elements.domain.value = settings.domain || '';
    form.elements.api_url.value = settings.api_url || '';
    form.elements.app_key.value = settings.app_key || '';
    form.elements.secret_key.value = '';
    form.elements.secret_key.placeholder = settings.secret_set ? 'Đã lưu Secret Key, để trống nếu không đổi' : 'Nhập API Secret Key';
    form.elements.device_code.value = settings.device_code || '';
    form.elements.poll_minutes.value = settings.poll_minutes || 10;
    form.elements.enabled.checked = Boolean(settings.enabled);
  }
  if (settings && $('#dahahiStatus')) $('#dahahiStatus').textContent = settings.last_status || (settings.last_sync_at ? `Đồng bộ gần nhất: ${settings.last_sync_at}` : 'Chưa đồng bộ DAHAHI.');
  const simulateEl = $('#simulateMember');
  if (simulateEl) { const prev = simulateEl.value; simulateEl.innerHTML = state.members.length ? memberOptions() : '<option value="">Chưa có hội viên, quét như khách mới</option>'; if (prev) simulateEl.value = prev; }
  const unknownEl = $('#unknownFaces');
  const unknownCard = $('#unknownFaceCard');
  if (unknownEl) {
    const unknown = state.faceEvents.filter((event) => event.result === 'rejected' && !event.member_id && event.external_member_id);
    if (unknownCard) unknownCard.classList.toggle('has-items', unknown.length > 0);
    const prevUnknown = {}; unknownEl.querySelectorAll?.('select').forEach((sel) => { prevUnknown[sel.id] = sel.value; });
    unknownEl.innerHTML = unknown.length ? unknown.map((event) => `
      <div class="list-item unknown-face-item">
        <div><strong>Mã mặt: ${esc(event.external_member_id)}</strong><br><small class="text-muted">${esc(event.occurred_at)}</small></div>
        <select id="unknownMember-${event.id}">${state.members.length ? memberOptions() : '<option value="">Chưa có hội viên</option>'}</select>
        <div class="actions">
          <button class="primary small-btn" onclick="newMemberFromFace(${event.id})">Thêm hội viên</button>
          <button class="secondary small-btn" onclick="assignFaceCode(${event.id})">Gắn hội viên</button>
          <button class="danger small-btn" onclick="deleteFaceEvent(${event.id})">Xóa</button>
        </div>
      </div>`).join('') : '<p class="empty-state">Không có khuôn mặt lạ nào đang chờ gắn hội viên.</p>';
    Object.entries(prevUnknown).forEach(([id, value]) => { const sel = document.getElementById(id); if (sel && value) sel.value = value; });
  }
}

async function deleteFaceEvent(eventId) {
  if (!confirm('Xóa lượt quét test này?')) return;
  try { await api(`/api/face-events/${eventId}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa lượt quét'); }
  catch (error) { toast(error.message, true); }
}

async function assignFaceCode(eventId) {
  const externalId = state.faceEvents.find((e) => e.id === eventId)?.external_member_id || '';
  if (!externalId) return;
  const memberId = Number($(`#unknownMember-${eventId}`)?.value || 0);
  if (!memberId) return;
  try {
    await api(`/api/members/${memberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
    await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
    await loadAll();
    toast('Đã gắn mặt, từ giờ quét là app tự nhận');
  } catch (error) { toast(error.message, true); }
}

function renderPos() {
  table($('#productsTable'), ['Sản phẩm', 'Đơn giá', 'Tồn kho', 'Thao tác'], state.products.map((p) => `
    <tr>
      <td><strong>${esc(p.name)}</strong></td>
      <td><strong>${money(p.price_vnd)}</strong></td>
      <td><strong>${p.stock}</strong>${p.stock <= 5 ? ' <span class="badge expired">Sắp hết</span>' : ''}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="newSale(${p.id})">Bán</button><button class="secondary small-btn" onclick="editProduct(${p.id})">Sửa</button><button class="danger small-btn" onclick="deleteProduct(${p.id})">Xóa</button></div></td>
    </tr>`));
  table($('#salesTable'), ['Thời gian', 'Sản phẩm', 'Khách mua', 'Thành tiền', 'Hình thức'], state.sales.map((s) => `
    <tr>
      <td><small class="text-muted">${esc(fmtUtcToLocal(s.created_at).slice(0, 16))}</small></td>
      <td><strong>${esc(s.product_name)}</strong> <span class="text-muted">×${s.quantity}</span></td>
      <td>${s.member_name ? memberCellButton(s.member_name, s.member_code, s.member_avatar, '', s.member_id) : '<span class="text-muted">Khách lẻ</span>'}</td>
      <td><strong>${money(s.total_vnd)}</strong></td>
      <td><span class="badge ${s.method === 'cash' ? 'active' : 'frozen'}">${s.method === 'cash' ? 'Tiền mặt' : 'CK'}</span></td>
    </tr>`));
}

function renderReports() {
  const report = state.report;
  if (!report) return;
  const form = $('#reportForm');
  if (form && !form.elements.from.value) form.elements.from.value = report.from;
  if (form && !form.elements.to.value) form.elements.to.value = report.to;
  const stats = [
    ['Tổng doanh thu', money(report.revenue_vnd), "showPage('payments')", ICONS.wallet],
    ['Doanh thu bán hàng', money(report.pos_revenue_vnd || 0), "showPage('pos')", ICONS.bag],
    ['Hoàn tiền hủy gói', money(report.refunds_vnd), "showPage('payments')", ICONS.undo],
    ['Chi phí vận hành', money(report.expenses_vnd), "", ICONS.receipt],
    ['Lợi nhuận ròng', money(report.profit_vnd), "", ICONS.chart],
    ['Hội viên mới', report.new_members, "showPage('members')", ICONS.userPlus],
    ['Tổng lượt check-in', report.checkins, "showPage('checkins')", ICONS.scan],
    ['Đang trong phòng', report.inside_now, "showPage('checkins')", ICONS.activity],
  ];
  $('#reportStats').innerHTML = stats.map(([label, value, action, icon]) => `<article class="stat ${action ? 'clickable' : ''}" ${action ? `onclick="${action}"` : ''}><div class="stat-top"><span>${label}</span><div class="stat-icon">${icon}</div></div><strong>${value}</strong></article>`).join('');
  $('#reportByPlan').innerHTML = report.by_plan.length ? report.by_plan.map((item) => `<div class="list-item"><strong>Gói ${esc(item.plan_name)}</strong><span>${item.invoices} hóa đơn · <strong>${money(item.revenue_vnd)}</strong></span></div>`).join('') : '<p class="empty-state">Chưa có doanh thu theo gói trong kỳ này.</p>';
  const maxHour = Math.max(...report.peak_hours.map((item) => item.total), 1);
  $('#reportPeakHours').innerHTML = report.peak_hours.length ? report.peak_hours.map((item) => `<div class="peak-row"><strong>${String(item.hour).padStart(2, '0')}:00</strong><span class="peak-bar-track"><span class="peak-bar" style="width:${Math.max(Math.round(item.total / maxHour * 100), 8)}%"></span></span><strong>${item.total} lượt</strong></div>`).join('') : '<p class="empty-state">Chưa có dữ liệu giờ cao điểm.</p>';
  $('#reportAtRisk').innerHTML = report.at_risk.length ? report.at_risk.map((item) => `<div class="list-item">${memberCell(item.full_name, item.code, item.avatar_path, item.last_checkin ? `Lần cuối ${item.last_checkin}` : 'Chưa check-in')}<button class="secondary small-btn" onclick="openMemberDetail(${item.id})">Hồ sơ</button></div>`).join('') : '<p class="empty-state">Tuyệt vời — không có hội viên đang tập nào nghỉ quá 14 ngày.</p>';
  const isAdmin = state.user?.role === 'admin';
  table($('#expensesTable'), ['Ngày chi', 'Danh mục', 'Số tiền', 'Ghi chú', 'Thao tác'], (report.expenses || []).map((e) => `
    <tr>
      <td>${esc(e.spent_on)}</td>
      <td><strong>${esc(e.category)}</strong></td>
      <td><span class="text-danger">${money(e.amount_vnd)}</span></td>
      <td>${esc(e.note || '—')}</td>
      <td>${isAdmin ? `<button class="danger small-btn" onclick="deleteExpense(${e.id})">Xóa</button>` : '—'}</td>
    </tr>`));
}

const auditActionText = {
  create_member: 'Thêm hội viên',
  update_member: 'Cập nhật hội viên',
  delete_member: 'Xóa hội viên',
  restore_member: 'Khôi phục hội viên',
  create_subscription: 'Đăng ký gói tập',
  renew_subscription: 'Gia hạn gói tập',
  change_subscription: 'Đổi gói tập',
  freeze_subscription: 'Bảo lưu gói tập',
  resume_subscription: 'Mở bảo lưu gói',
  cancel_subscription: 'Hủy gói & hoàn tiền',
  transfer_subscription: 'Chuyển nhượng gói',
  record_payment: 'Thu tiền hóa đơn',
  delete_payment: 'Hủy phiếu thu',
  sepay_payment: 'Thu tự động SePay',
  create_sale: 'Bán hàng tại quầy',
  cancel_sale: 'Hủy đơn bán hàng',
  create_expense: 'Ghi chi phí',
  delete_expense: 'Xóa chi phí',
  create_user: 'Tạo tài khoản',
  update_user: 'Cập nhật tài khoản',
  login_failed: 'Đăng nhập thất bại',
  login_locked: 'Khóa tạm đăng nhập',
  login_unlocked: 'Mở khóa đăng nhập',
  update_vietqr_settings: 'Đổi cài đặt VietQR',
  update_dahahi_settings: 'Đổi cài đặt máy quét',
  settings_change_denied: 'Chặn đổi cài đặt trái quyền',
  optimize_database: 'Dọn nhẹ & sao lưu dữ liệu',
};

function renderDbHealth() {
  const box = $('#dbHealthBox');
  if (!box) return;
  const h = state.dbHealth;
  if (!h) {
    box.innerHTML = '<span class="summary-pill">Đang tải thông tin dữ liệu...</span>';
    return;
  }
  box.innerHTML = `
    <span class="summary-pill paid">Toàn vẹn SQLite: <strong>${esc(String(h.integrity || 'ok').toUpperCase())}</strong></span>
    <span class="summary-pill">Dung lượng DB: <strong>${h.db_size_kb} KB</strong></span>
    <span class="summary-pill">Ảnh mặt tách riêng: <strong>${h.faces_count} ảnh (${h.faces_size_kb} KB)</strong></span>
    <span class="summary-pill">Sao lưu tự động: <strong>${h.backups_count} bản${h.latest_backup ? ` · mới nhất ${esc(h.latest_backup)}` : ''}</strong></span>
    <span class="summary-pill">Bản ghi: <strong>${h.counts?.members || 0} HV · ${h.counts?.checkins || 0} ra vào · ${h.counts?.invoices || 0} HĐ</strong></span>`;
}

async function runOptimizeDb() {
  const btn = $('#optimizeDbBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'Đang tối ưu...'; }
  try {
    const res = await api('/api/data/optimize', { method: 'POST', body: '{}' });
    state.dbHealth = res.health;
    renderDbHealth();
    toast(`Đã tối ưu DB (${res.health.db_size_kb} KB) & tạo bản sao lưu ${res.backup_file}`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Dọn nhẹ & Sao lưu ngay'; }
  }
}

function renderUsers() {
  table($('#usersTable'), ['Tài khoản', 'Họ tên', 'Vai trò', 'Trạng thái', 'Thao tác'], state.users.map((u) => `
    <tr>
      <td><strong>${esc(u.username)}</strong></td>
      <td>${esc(u.full_name || '—')}</td>
      <td><span class="badge ${u.role === 'admin' ? 'trial' : u.role === 'trainer' ? 'frozen' : 'active'}">${esc(roleLabel[u.role] || u.role)}</span></td>
      <td>${u.is_active ? '<span class="badge active">Đang dùng</span>' : '<span class="badge expired">Đã khóa</span>'}</td>
      <td><button class="secondary small-btn" onclick="editUser(${u.id})">Sửa</button></td>
    </tr>`));
  $('#auditList').innerHTML = state.auditLogs.length ? state.auditLogs.map((item) => `<div class="list-item"><div><strong>${esc(auditActionText[item.action] || item.action)}</strong><br><small class="text-muted">${esc(item.detail || '')}</small></div><span style="text-align:right"><strong>${esc(item.username || 'Hệ thống')}</strong><br><small class="text-muted">${esc(fmtUtcToLocal(item.created_at))}</small></span></div>`).join('') : '<p class="empty-state">Chưa có nhật ký thao tác.</p>';
  renderDbHealth();
}

function productForm(product = {}) {
  return `<label>Tên sản phẩm<input name="name" value="${esc(product.name || '')}" required /></label><label>Giá<input name="price_vnd" type="text" inputmode="numeric" data-money value="${product.price_vnd || 0}" /></label><label>Tồn kho<input name="stock" type="number" min="0" value="${product.stock || 0}" /></label>`;
}
function newProduct() { openModal('Thêm sản phẩm', productForm(), (data) => api('/api/products', { method: 'POST', body: JSON.stringify({ name: data.name, price_vnd: Number(data.price_vnd || 0), stock: Number(data.stock || 0) }) })); }
function editProduct(id) { const p = state.products.find((item) => item.id === id); openModal('Sửa sản phẩm', productForm(p), (data) => api(`/api/products/${id}`, { method: 'PUT', body: JSON.stringify({ name: data.name, price_vnd: Number(data.price_vnd || 0), stock: Number(data.stock || 0) }) })); }
async function deleteProduct(id) { if (!confirm('Xóa sản phẩm này?')) return; await api(`/api/products/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }
function newSale(productId = '') {
  const options = state.products.map((p) => `<option value="${p.id}" ${String(p.id) === String(productId) ? 'selected' : ''}>${esc(p.name)} - ${money(p.price_vnd)} (còn ${p.stock})</option>`).join('');
  openModal('Bán hàng', `<label>Sản phẩm<select name="product_id">${options}</select></label><label>Số lượng<input name="quantity" type="number" min="1" value="1" /></label><label>Hội viên<select name="member_id"><option value="">Khách lẻ</option>${memberOptions()}</select></label><label>Phương thức<select name="method"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản</option></select></label>`, (data) => api('/api/sales', { method: 'POST', body: JSON.stringify({ product_id: Number(data.product_id), quantity: Number(data.quantity || 1), member_id: data.member_id ? Number(data.member_id) : null, method: data.method }) }));
}
async function downloadBackup() {
  const response = await fetch('/api/backup', { headers: { Authorization: `Bearer ${state.token}` } });
  if (!response.ok) { toast('Không tải được bản sao lưu', true); return; }
  const blob = await response.blob();
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `qlgym-backup-${localDateText(new Date())}.db`;
  link.click();
  URL.revokeObjectURL(link.href);
}
function startTrialPrompt(memberId) {
  openModal('Cho tập thử', `<label>Số ngày tập thử<input name="days" type="number" min="1" max="30" value="1" /></label>`, async (data) => {
    const result = await api(`/api/members/${memberId}/trial`, { method: 'POST', body: JSON.stringify({ days: Number(data.days || 1) }) });
    setTimeout(() => openMemberDetail(memberId), 350);
    return result;
  });
}
function addMeasurementPrompt(memberId) {
  openModal('Nhập chỉ số cơ thể', `<label>Ngày đo<input name="measured_on" type="date" value="${localDateText(new Date())}" /></label><label>Cân nặng (kg)<input name="weight_kg" type="number" step="0.1" min="0" /></label><label>Chiều cao (cm)<input name="height_cm" type="number" step="0.1" min="0" /></label><label>Mỡ cơ thể (%)<input name="body_fat_percent" type="number" step="0.1" min="0" /></label><label class="full">Ghi chú<input name="note" /></label>`, async (data) => {
    const result = await api(`/api/members/${memberId}/measurements`, { method: 'POST', body: JSON.stringify(data) });
    setTimeout(() => openMemberDetail(memberId), 350);
    return result;
  });
}
function printReceipt(invoiceId) {
  const invoice = state.invoices.find((item) => item.id === invoiceId);
  if (!invoice) return;
  if (invoice.status === 'cancelled') { toast('Hóa đơn đã hủy, không in biên nhận được', true); return; }
  const win = window.open('', '_blank');
  if (!win) { toast('Trình duyệt chặn cửa sổ in, cho phép popup cho trang này rồi in lại', true); return; }
  win.document.write(`<html><head><title>Biên nhận ${esc(invoice.code || '')}</title><style>body{font-family:Inter,'Segoe UI',Arial,sans-serif;padding:28px;color:#0f172a;max-width:480px;margin:0 auto}.box{border:1.5px solid #cbd5e1;border-radius:14px;padding:22px}h2{margin:0;font-size:20px;letter-spacing:.02em}.sub{margin:4px 0 16px;color:#64748b;font-size:13px;border-bottom:1px dashed #cbd5e1;padding-bottom:12px}.row{display:flex;justify-content:space-between;padding:7px 0;border-bottom:1px solid #f1f5f9;font-size:14px}.row.total{border-top:1.5px dashed #cbd5e1;border-bottom:0;margin-top:6px;padding-top:10px;font-size:15px}.foot{margin-top:16px;font-size:12px;color:#64748b;text-align:center}</style></head><body><div class="box"><h2>CLUB GYM BẮC CƯỜNG</h2><p class="sub">Biên nhận thanh toán dịch vụ phòng tập</p><div class="row"><span>Mã hóa đơn</span><strong>${esc(invoice.code || '')}</strong></div><div class="row"><span>Hội viên</span><strong>${esc(invoice.member_name)} (${esc(invoice.member_code)})</strong></div><div class="row"><span>Gói tập</span><span>${esc(invoice.plan_name || '')}</span></div><div class="row"><span>Tổng giá gói</span><span>${money(invoice.total_vnd)}</span></div><div class="row"><span>Giảm giá</span><span>${money(invoice.discount_vnd)}</span></div><div class="row"><span>Đã thu</span><strong>${money(invoice.paid_vnd)}</strong></div>${invoice.paid_vnd > 0 && invoice.last_paid_at ? `<div class="row"><span>Ngày thanh toán</span><span>${esc(String(invoice.last_paid_at).slice(0, 10))}</span></div>` : ''}<div class="row total"><span>Còn nợ</span><strong>${money(invoice.debt_vnd)}</strong></div><p class="foot">Ngày in: ${new Date().toLocaleString('vi-VN')} · Cảm ơn quý hội viên!</p></div><script>window.print()</` + `script></body></html>`);
  win.document.close();
}

function newExpense() {
  openModal('Thêm chi phí', `<label>Ngày chi<input name="spent_on" type="date" value="${localDateText(new Date())}" required /></label><label>Danh mục<input name="category" placeholder="Điện, nước, lương, sửa chữa..." required /></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money required /></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/expenses', { method: 'POST', body: JSON.stringify({ ...data, amount_vnd: Number(data.amount_vnd) }) }));
}
async function deleteExpense(id) { if (!confirm('Xóa chi phí này?')) return; await api(`/api/expenses/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }
async function exportCsv(kind) {
  const response = await fetch(`/api/reports/export?kind=${kind}`, { headers: { Authorization: `Bearer ${state.token}` } });
  if (!response.ok) { toast('Không xuất được dữ liệu', true); return; }
  const blob = await response.blob();
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `qlgym-${kind}-${localDateText(new Date())}.csv`;
  link.click();
  URL.revokeObjectURL(link.href);
}

function newUser() {
  openModal('Thêm tài khoản', `<label>Tên đăng nhập<input name="username" required /></label><label>Họ tên<input name="full_name" /></label><label>Mật khẩu<input name="password" type="password" required /></label><label>Vai trò<select name="role"><option value="staff">Nhân viên</option><option value="trainer">PT</option><option value="admin">Quản trị viên</option></select></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p>`, (data) => api('/api/users', { method: 'POST', body: JSON.stringify(data) }));
}
function editUser(id) {
  const u = state.users.find((item) => item.id === id);
  openModal('Sửa tài khoản', `<label>Họ tên<input name="full_name" value="${esc(u.full_name || '')}" /></label><label>Vai trò<select name="role"><option value="staff" ${u.role === 'staff' ? 'selected' : ''}>Nhân viên</option><option value="trainer" ${u.role === 'trainer' ? 'selected' : ''}>PT</option><option value="admin" ${u.role === 'admin' ? 'selected' : ''}>Quản trị viên</option></select></label><label class="full">Mật khẩu mới (để trống nếu không đổi)<input name="password" type="password" /></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p><label class="checkbox full"><input name="is_active" type="checkbox" ${u.is_active ? 'checked' : ''} /> Đang dùng</label>`, (data) => api(`/api/users/${id}`, { method: 'PUT', body: JSON.stringify({ ...data, is_active: data.is_active === 'on' || data.is_active === true }) }));
}

function freezeSubscription(id) {
  openModal('Bảo lưu gói', `<label>Số ngày bảo lưu<input name="days" type="number" min="1" required /></label><label>Lý do<input name="reason" placeholder="Đi công tác, chấn thương..." /></label><p class="device-info full">Trong thời gian bảo lưu hội viên không check-in được; ngày hết hạn tự cộng thêm số ngày bảo lưu.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${id}/freeze`, { method: 'POST', body: JSON.stringify({ days: Number(data.days), reason: data.reason }) });
    setTimeout(() => openMemberDetail(result.member_id), 350);
    return result;
  });
}
async function resumeSubscription(id) { try { const result = await api(`/api/subscriptions/${id}/resume`, { method: 'POST', body: '{}' }); await loadAll(); toast('Đã mở bảo lưu'); openMemberDetail(result.member_id); } catch (error) { toast(error.message, true); } }
function cancelSubscription(id) {
  openModal('Hủy gói & hoàn tiền', `<label class="full">Lý do hủy<input name="reason" /></label><p class="device-info full">App tự tính phần đã dùng theo ngày/buổi; phần tiền đã trả vượt phần đã dùng sẽ ghi hoàn tiền và hủy hóa đơn.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${id}/cancel`, { method: 'POST', body: JSON.stringify({ reason: data.reason }) });
    setTimeout(() => { toast(`Đã hủy gói, hoàn ${money(result.refund_vnd || 0)}`); openMemberDetail(result.member_id); }, 350);
    return result;
  });
}
function transferSubscription(id) {
  openModal('Chuyển nhượng gói', `<label class="full">Hội viên nhận<select name="to_member_id">${memberOptions()}</select></label><p class="device-info full">Gói và hóa đơn chuyển sang hội viên nhận, giữ nguyên ngày hết hạn và số buổi còn lại.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${id}/transfer`, { method: 'POST', body: JSON.stringify({ to_member_id: Number(data.to_member_id) }) });
    setTimeout(() => openMemberDetail(result.member_id), 350);
    return result;
  });
}

function renderActivePage() {
  switch (state.page) {
    case 'dashboard': renderDashboard().catch((e) => toast(e.message, true)); break;
    case 'members': renderMembers(); break;
    case 'plans': renderPlans(); break;
    case 'promotions': renderPromotions(); break;
    case 'subscriptions': renderSubscriptions(); break;
    case 'payments': renderPayments(); break;
    case 'checkins': renderCheckins(); renderKiosk(); break;
    case 'pos': renderPos(); break;
    case 'reports': renderReports(); break;
    case 'users': renderUsers(); break;
    default: break;
  }
}

function renderAll() {
  applyRoleVisibility();
  renderBell();
  fillVietqrForm();
  const closeBtn = document.querySelector('#closeShopBtn');
  if (closeBtn) closeBtn.classList.toggle('hidden', state.user?.role === 'trainer');
  renderActivePage();
}

function showPage(page) {
  state.page = page;
  document.querySelectorAll('.nav').forEach((btn) => btn.classList.toggle('active', btn.dataset.page === page));
  document.querySelectorAll('.page').forEach((el) => el.classList.add('hidden'));
  $(`#${page}Page`)?.classList.remove('hidden');
  $('#pageTitle').textContent = pageMeta[page][0];
  $('#pageSubtitle').textContent = pageMeta[page][1];
  renderActivePage();
}

let modalSeq = 0;
function openModal(title, fieldsHtml, onSubmit, showSubmit = true) {
  const myModalSeq = ++modalSeq;
  $('#modalTitle').textContent = title;
  const form = $('#modalForm');
  form.innerHTML = `<div class="form-grid">${fieldsHtml}</div>${showSubmit ? '<div class="modal-actions"><button class="secondary" type="button" onclick="closeModal()">Đóng</button><button class="primary" type="submit">Lưu thông tin</button></div>' : ''}`;
  $('#modal').classList.remove('hidden');
  form.querySelectorAll('[data-money]').forEach((input) => {
    const format = () => { const digits = input.value.replace(/\D/g, ''); input.value = digits ? Number(digits).toLocaleString('vi-VN') : ''; };
    format();
    input.addEventListener('input', format);
  });
  form.querySelector('input:not([type="hidden"]), select, textarea')?.focus();
  let saving = false;
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (saving) return;
    saving = true;
    const saveButton = form.querySelector('button[type="submit"]');
    if (saveButton) { saveButton.disabled = true; saveButton.textContent = 'Đang lưu...'; }
    const data = Object.fromEntries(new FormData(form).entries());
    form.querySelectorAll('[data-money]').forEach((input) => { data[input.name] = input.value.replace(/\D/g, ''); });
    document.querySelectorAll('#modalForm input[type="checkbox"]').forEach((input) => { data[input.name] = input.checked; });
    try { await onSubmit(data); }
    catch (error) { toast(error.message, true); saving = false; if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu thông tin'; } return; }
    if (myModalSeq === modalSeq) closeModal();
    try { await loadAll(); toast('Đã lưu thành công'); }
    catch { toast('Đã lưu, nhưng tải lại dữ liệu lỗi — bấm Làm mới để xem bản mới nhất', true); }
    saving = false;
    if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu thông tin'; }
  };
}

let enrollStream = null;
let enrollTimer = null;
let enrollGen = 0;
function stopEnrollCamera() {
  enrollGen++;
  enrollStream?.getTracks().forEach((track) => track.stop());
  enrollStream = null;
  if (enrollTimer) { clearInterval(enrollTimer); enrollTimer = null; }
}

function closeModal() {
  modalSeq++;
  vietqrSeq++;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  stopEnrollCamera();
  document.querySelector('.modal-card')?.classList.remove('wide');
  $('#modal').classList.add('hidden');
}

function memberOptions(selected = '') { return state.members.map((m) => `<option value="${m.id}" ${String(m.id) === String(selected) ? 'selected' : ''}>${esc(m.full_name)} (${esc(m.code)})</option>`).join(''); }
function planOptions(selected = '') { return state.plans.filter((p) => p.is_active).map((p) => `<option value="${p.id}" ${String(p.id) === String(selected) ? 'selected' : ''}>${esc(p.name)} - ${money(p.price_vnd)}</option>`).join(''); }
function invoiceOptions(selected = '') { return state.invoices.filter((i) => i.debt_vnd > 0).map((i) => `<option value="${i.id}" ${String(i.id) === String(selected) ? 'selected' : ''}>${esc(i.code || '')} · ${esc(i.member_name)} - còn nợ ${money(i.debt_vnd)}</option>`).join(''); }
function promotionAudienceLabel(promotion) {
  if (promotion.applies_to === 'new_member') return 'thành viên mới';
  if (promotion.applies_to === 'renewal') return 'gia hạn';
  return 'mọi đăng ký';
}
function memberIsNew(memberId) {
  if (!memberId) return true;
  return !state.subscriptions.some((s) => s.member_id === Number(memberId));
}
function eligiblePromotions(memberId = '', planId = '') {
  const isNew = memberIsNew(memberId);
  return state.promotions.filter((p) => {
    if (p.status !== 'active') return false;
    if (p.plan_id && planId && Number(p.plan_id) !== Number(planId)) return false;
    if (p.applies_to === 'new_member' && !isNew) return false;
    if (p.applies_to === 'renewal' && isNew) return false;
    return true;
  });
}
function promotionValue(promotion, plan) {
  if (!plan) return 0;
  if (promotion.benefit_type === 'discount_percent') return Math.round(plan.price_vnd * promotion.discount_value / 100);
  if (promotion.benefit_type === 'discount_fixed') return Math.min(promotion.discount_value, plan.price_vnd);
  return Math.round(plan.price_vnd * (promotion.bonus_days || 0) / Math.max(plan.duration_months * 30, 1));
}
function bestPromotionId(memberId = '', planId = '') {
  const plan = state.plans.find((p) => p.id === Number(planId));
  const eligible = eligiblePromotions(memberId, planId);
  if (!eligible.length) return '';
  return eligible.slice().sort((a, b) => promotionValue(b, plan) - promotionValue(a, plan))[0].id;
}
function promotionOptions(selected = '', memberId = '', planId = '') {
  const chosen = selected === '' ? bestPromotionId(memberId, planId) : selected;
  return `<option value="">Không áp dụng</option>` + eligiblePromotions(memberId, planId).map((p) => `<option value="${p.id}" ${String(p.id) === String(chosen) ? 'selected' : ''}>${esc(p.name)} - ${esc(promotionBenefit(p))} (${promotionAudienceLabel(p)})</option>`).join('');
}
function planOptionsWithAll(selected = '') { return `<option value="">Tất cả gói</option>` + state.plans.map((p) => `<option value="${p.id}" ${String(p.id) === String(selected) ? 'selected' : ''}>${esc(p.name)}</option>`).join(''); }

function memberForm(member = {}) {
  return `
    <input type="hidden" name="expected_version" value="${esc(member.version ?? '')}" />
    <label>Họ tên<input name="full_name" value="${esc(member.full_name || '')}" required /></label>
    <label>Số điện thoại<input name="phone" value="${esc(member.phone || '')}" required /></label>
    <label>Ngày sinh<input name="birth_date" type="date" value="${esc(member.birth_date || '')}" /></label>
    <div class="avatar-field full">
      ${avatarHtml(member.full_name || '?', member.avatar_path, 'member-avatar large')}
      <label>Ảnh mặt hội viên<small>${member.avatar_path ? 'Ảnh đã nhận từ máy quét. Chỉ cần hỏi tên và số điện thoại rồi lưu.' : 'Bảo khách đưa mặt vào máy quét trước, ảnh sẽ tự nhảy vào đây. Chưa quét thì lưu xong app sẽ chờ quét.'}</small></label>
      <input name="avatar_path" type="hidden" value="${esc(member.avatar_path || '')}" />
    </div>
    <details class="full more-fields"><summary>Thông tin thêm (Email, Giới tính, Địa chỉ, Ghi chú)</summary><div class="form-grid">
      <label>Email<input name="email" value="${esc(member.email || '')}" /></label>
      <label>Giới tính<input name="gender" value="${esc(member.gender || '')}" placeholder="Nam/Nữ" /></label>
      <label class="full">Địa chỉ<input name="address" value="${esc(member.address || '')}" /></label>
      <label class="full">Ghi chú<textarea name="note">${esc(member.note || '')}</textarea></label>
    </div></details>
    ${member.id ? '' : `<label>Gói tập đăng ký ngay<select name="plan_id" onchange="togglePaidAmount(this)"><option value="">Chưa chọn gói</option>${planOptions()}</select></label><label id="paidAmountField" style="display:none">Thu tiền ngay<input name="paid_amount" data-money inputmode="numeric" placeholder="0" /></label><label>Cho tập thử (số ngày, 0 = không)<input name="trial_days" type="number" min="0" max="30" value="0" /></label>`}
    <label class="checkbox full"><input name="is_locked" type="checkbox" ${member.is_locked ? 'checked' : ''} /> Tạm khóa hội viên</label>`;
}
function togglePaidAmount(select) { const field = select.closest('form')?.querySelector('#paidAmountField'); if (field) field.style.display = select.value ? '' : 'none'; }

function showFaceEnroll(member) {
  state.pendingFaceMemberId = member.id;
  openModal('Đăng ký mặt DAH-1017', `
    <div class="face-enroll full">
      ${avatarHtml(member.full_name, member.avatar_path, 'member-avatar large')}
      <div>
        <strong>${esc(member.full_name)}</strong>
        <p>Bảo hội viên đưa mặt vào máy DAH-1017 để đăng ký mặt. Máy tự tạo mã theo khuôn mặt, không cần nhập mã tay.</p>
        <p>Đăng ký xong cho hội viên quét thử một lần. App đang chờ, nhận được mã máy gửi về sẽ tự gắn cho hội viên này và từ giờ quét là tự điểm danh.</p>
      </div>
    </div>`, async () => {}, false);
}
function latestUnknownFace() {
  const cutoff = Date.now() - 120000;
  return state.faceEvents.find((event) => {
    if (event.result !== 'rejected' || event.member_id || !event.external_member_id) return false;
    if (state.consumedFaceEvents?.has(event.id)) return false;
    const when = Date.parse(String(event.occurred_at || event.created_at || '').replace(' ', 'T'));
    return Number.isFinite(when) && when >= cutoff;
  });
}
async function createMemberWithPlan(data) {
  const planId = data.plan_id;
  const paidAmount = Number(String(data.paid_amount || '0').replace(/\D/g, '')) || 0;
  delete data.plan_id;
  delete data.paid_amount;
  const member = await api('/api/members', { method: 'POST', body: JSON.stringify(data) });
  if (planId) {
    let subscription;
    try {
      subscription = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: member.id, plan_id: Number(planId) }) });
    } catch (error) {
      await api(`/api/members/${member.id}`, { method: 'DELETE' }).catch(() => {});
      throw error;
    }
    await loadAll();
    const invoice = state.invoices.find((item) => item.subscription_id === subscription.id);
    const payable = invoice ? Math.min(paidAmount, invoice.debt_vnd) : 0;
    if (invoice && payable > 0) {
      await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: invoice.id, amount_vnd: payable }) });
    } else if (invoice && invoice.debt_vnd > 0) {
      setTimeout(() => newPayment(invoice.id), 400);
    }
  }
  return member;
}
function newMemberFromFace(eventId) {
  const event = state.faceEvents.find((item) => item.id === eventId) || latestUnknownFace();
  const image = event ? faceEventImage(event) : '';
  openModal('Thêm hội viên', memberForm({ avatar_path: image }), async (data) => {
    const hadPlanOrTrial = Boolean(data.plan_id || Number(data.trial_days || 0) > 0);
    const member = await createMemberWithPlan(data);
    if (event?.external_member_id) {
      await api(`/api/members/${member.id}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: event.external_member_id }) });
      if (hadPlanOrTrial) {
        await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: event.external_member_id, attenImage: image }) }).catch(() => null);
      }
      state.consumedFaceEvents = state.consumedFaceEvents || new Set();
      state.consumedFaceEvents.add(event.id);
      toast('Đã gắn ảnh và mã mặt từ máy quét cho hội viên');
    }
    return member;
  });
}
function frameQuality(video) {
  if (!video.videoWidth || video.readyState < 2) return { ok: false, message: 'Camera chưa bật, kiểm tra quyền camera trên trình duyệt' };
  const canvas = document.createElement('canvas');
  canvas.width = 160; canvas.height = 120;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(video, 0, 0, 160, 120);
  const pixels = ctx.getImageData(0, 0, 160, 120).data;
  let brightness = 0; let edges = 0; let count = 0;
  for (let y = 0; y < 120; y += 2) {
    for (let x = 0; x < 160; x += 2) {
      const i = (y * 160 + x) * 4;
      const gray = (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
      brightness += gray; count += 1;
      if (x + 2 < 160) {
        const j = (y * 160 + x + 2) * 4;
        edges += Math.abs(gray - (pixels[j] + pixels[j + 1] + pixels[j + 2]) / 3);
      }
    }
  }
  brightness /= count;
  const sharpness = edges / count;
  if (brightness < 55) return { ok: false, message: 'Thiếu sáng, đưa mặt ra chỗ sáng hơn' };
  if (brightness > 225) return { ok: false, message: 'Quá sáng, tránh ngược sáng' };
  if (sharpness < 6) return { ok: false, message: 'Mặt chưa nét, đưa mặt gần camera hơn và giữ yên' };
  let cBright = 0, cEdge = 0, cCount = 0;
  for (let y = 0; y < 120; y += 2) {
    for (let x = 0; x < 160; x += 2) {
      const i = (y * 160 + x) * 4;
      const gray = (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
      const inCenter = x >= 48 && x < 112 && y >= 24 && y < 96;
      if (inCenter && x + 2 < 160) {
        const j = (y * 160 + x + 2) * 4;
        cEdge += Math.abs(gray - (pixels[j] + pixels[j + 1] + pixels[j + 2]) / 3);
      }
      if (inCenter) { cBright += gray; cCount += 1; }
    }
  }
  const centerSharp = cEdge / Math.max(cCount, 1);
  const centerBright = cBright / Math.max(cCount, 1);
  if (centerBright < 55 || centerBright > 225) return { ok: false, message: 'Đưa mặt vào giữa khung, tránh tối hoặc chói ở giữa' };
  if (centerSharp < 6) return { ok: false, message: 'Đưa mặt vào chính giữa khung và giữ yên cho nét' };
  return { ok: true, message: 'Mặt đã nét, đang chụp…' };
}
async function showCameraEnroll() {
  openModal('Quét mặt hội viên mới', `
    <div class="full">
      <div class="face-frame"><video id="enrollVideo" autoplay playsinline muted style="width:100%;border-radius:16px;background:#0f172a"></video><div class="face-guide"></div></div>
      <p id="enrollStatus" class="device-info" style="margin:12px 0">Đang mở camera… Đưa mặt vào giữa khung, đủ sáng và giữ yên để ảnh nét, sau này máy mới nhận diện đúng.</p>
      <div class="actions"><button class="primary" type="button" onclick="skipCameraEnroll()">Nhập tay không quét camera</button><button class="secondary" type="button" onclick="closeModal()">Hủy</button></div>
    </div>`, async () => {}, false);
  const video = $('#enrollVideo');
  const status = $('#enrollStatus');
  const myEnrollGen = ++enrollGen;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true });
    if (myEnrollGen !== enrollGen) { stream.getTracks().forEach((track) => track.stop()); return; }
    enrollStream = stream;
    video.srcObject = enrollStream;
    enrollStream.getTracks().forEach((track) => track.addEventListener('ended', () => {
      if (enrollTimer) { clearInterval(enrollTimer); enrollTimer = null; }
      status.textContent = 'Camera đã tắt, bật lại camera rồi bấm Thêm hội viên để quét lại.';
    }));
  } catch {
    status.textContent = 'Không mở được camera trên máy này. Bấm "Nhập tay không quét camera", hoặc bảo khách đưa mặt vào máy DAH-1017.';
    return;
  }
  let goodFrames = 0;
  enrollTimer = setInterval(async () => {
    if (!video.videoWidth) return;
    const quality = frameQuality(video);
    status.textContent = quality.message;
    goodFrames = quality.ok ? goodFrames + 1 : 0;
    if (goodFrames >= 3) {
      const canvas = document.createElement('canvas');
      canvas.width = 480; canvas.height = 360;
      canvas.getContext('2d').drawImage(video, 0, 0, 480, 360);
      const image = canvas.toDataURL('image/jpeg', 0.85);
      stopEnrollCamera();
      const code = `FACE-${Math.floor(1000 + Math.random() * 9000)}`;
      await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code, attenImage: image }) }).catch(() => null);
      state.lastFaceEventId = null;
      await loadAll();
      const event = latestUnknownFace();
      if (event) newMemberFromFace(event.id);
    }
  }, 500);
}
function skipCameraEnroll() {
  stopEnrollCamera();
  openModal('Thêm hội viên', memberForm(), async (data) => {
    const member = await createMemberWithPlan(data);
    setTimeout(() => showFaceEnroll(member), 350);
    return member;
  });
}
function newMember() {
  const unknown = latestUnknownFace();
  if (unknown) { newMemberFromFace(unknown.id); return; }
  showCameraEnroll();
}
function editMember(id) { const m = state.members.find((x) => x.id === id); openModal('Sửa hội viên', memberForm(m), (data) => api(`/api/members/${id}`, { method: 'PUT', body: JSON.stringify(data) })); }
async function deleteMember(id) { if (!confirm('Xóa hội viên này? Lịch sử vẫn được giữ.')) return; await api(`/api/members/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function planForm(plan = {}) {
  return `
    <input type="hidden" name="expected_version" value="${esc(plan.version ?? '')}" />
    <label>Thời hạn (tháng)<input name="duration_months" type="number" min="1" step="1" value="${plan.duration_months || 1}" placeholder="Ví dụ: 1, 3, 6, 12" required /></label>
    <label>Giá (VNĐ)<input name="price_vnd" type="text" inputmode="numeric" data-money value="${esc(plan.price_vnd || '')}" required /></label>
    <label class="full">Số buổi (để trống = không giới hạn)<input name="session_limit" type="number" min="1" value="${esc(plan.session_limit || '')}" /></label>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${plan.is_active === 0 ? '' : 'checked'} /> Đang bán gói này</label>`;
}
function normalizePlan(data) { data.price_vnd = Number(data.price_vnd); data.duration_months = Number(data.duration_months); data.name = `${data.duration_months} tháng`; data.description = ''; data.session_limit = data.session_limit === '' ? null : Number(data.session_limit); return data; }
function newPlan() { openModal('Thêm gói tập', planForm(), (data) => api('/api/plans', { method: 'POST', body: JSON.stringify(normalizePlan(data)) })); }
function editPlan(id) { const p = state.plans.find((x) => x.id === id); openModal('Sửa gói tập', planForm(p), (data) => api(`/api/plans/${id}`, { method: 'PUT', body: JSON.stringify(normalizePlan(data)) })); }
async function deletePlan(id) { if (!confirm('Xóa gói tập này?')) return; await api(`/api/plans/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function promotionForm(promotion = {}) {
  return `
    <input type="hidden" name="expected_version" value="${esc(promotion.version ?? '')}" />
    <label>Tên chương trình<input name="name" value="${esc(promotion.name || '')}" required /></label>
    <label>Áp dụng cho gói<select name="plan_id">${planOptionsWithAll(promotion.plan_id || '')}</select></label>
    <label>Từ ngày<input name="start_date" type="date" value="${esc(promotion.start_date || '')}" required /></label>
    <label>Đến ngày<input name="end_date" type="date" value="${esc(promotion.end_date || '')}" required /></label>
    <label>Loại ưu đãi<select name="benefit_type" onchange="togglePromotionFields(this)">
      <option value="discount_percent" ${promotion.benefit_type === 'discount_percent' ? 'selected' : ''}>Giảm theo %</option>
      <option value="discount_fixed" ${promotion.benefit_type === 'discount_fixed' ? 'selected' : ''}>Giảm tiền cố định</option>
      <option value="bonus_days" ${promotion.benefit_type === 'bonus_days' ? 'selected' : ''}>Tặng thêm ngày tập</option>
    </select></label>
    <label id="promoDiscountField"><span id="promoDiscountLabel">Giá trị giảm</span><input name="discount_value" type="number" min="0" value="${esc(promotion.discount_value || '')}" /></label>
    <label id="promoBonusField">Số ngày tặng thêm<input name="bonus_days" type="number" min="0" value="${esc(promotion.bonus_days || '')}" /></label>
    <label class="full">Áp dụng cho<select name="applies_to">
      <option value="all" ${promotion.applies_to === 'all' ? 'selected' : ''}>Mọi đăng ký</option>
      <option value="new_member" ${promotion.applies_to === 'new_member' ? 'selected' : ''}>Chỉ thành viên mới đăng ký lần đầu</option>
      <option value="renewal" ${promotion.applies_to === 'renewal' ? 'selected' : ''}>Chỉ thành viên gia hạn</option>
    </select></label>
    <p class="device-info full">Khuyến mại tính theo ngày đăng ký: đăng ký trong thời gian khuyến mại thì được hưởng, kể cả ngày bắt đầu tập nằm sau đợt khuyến mại.</p>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${promotion.is_active === 0 ? '' : 'checked'} /> Bật chương trình</label>`;
}
function togglePromotionFields(select) {
  if (!select) return;
  const form = select.closest('form');
  const isBonus = select.value === 'bonus_days';
  const discountField = form.querySelector('#promoDiscountField');
  const bonusField = form.querySelector('#promoBonusField');
  if (discountField) discountField.style.display = isBonus ? 'none' : '';
  if (bonusField) bonusField.style.display = isBonus ? '' : 'none';
  const label = form.querySelector('#promoDiscountLabel');
  if (label) label.textContent = select.value === 'discount_percent' ? 'Giá trị giảm (%)' : 'Giá trị giảm (VNĐ)';
}
function normalizePromotion(data) { data.plan_id = data.plan_id === '' ? null : Number(data.plan_id); data.discount_value = Number(data.discount_value || 0); data.bonus_days = Number(data.bonus_days || 0); if (data.benefit_type === 'bonus_days') data.discount_value = 0; else data.bonus_days = 0; return data; }
function newPromotion() { openModal('Thêm khuyến mại', promotionForm(), (data) => api('/api/promotions', { method: 'POST', body: JSON.stringify(normalizePromotion(data)) })); togglePromotionFields(document.querySelector('#modalForm select[name="benefit_type"]')); }
function editPromotion(id) { const p = state.promotions.find((x) => x.id === id); openModal('Sửa khuyến mại', promotionForm(p), (data) => api(`/api/promotions/${id}`, { method: 'PUT', body: JSON.stringify(normalizePromotion(data)) })); togglePromotionFields(document.querySelector('#modalForm select[name="benefit_type"]')); }
async function deletePromotion(id) { if (!confirm('Xóa chương trình khuyến mại này?')) return; await api(`/api/promotions/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function localDateText(d) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
function subscriptionEndDate(startText, months, bonusDays = 0) {
  const start = startText ? new Date(`${startText}T00:00:00`) : new Date();
  const targetMonth = start.getMonth() + Number(months);
  const targetYear = start.getFullYear() + Math.floor(targetMonth / 12);
  const month = ((targetMonth % 12) + 12) % 12;
  const lastDay = new Date(targetYear, month + 1, 0).getDate();
  const end = new Date(targetYear, month, Math.min(start.getDate(), lastDay));
  end.setDate(end.getDate() - 1 + Number(bonusDays || 0));
  return localDateText(end);
}
function updateSubscriptionPreview(refreshPromotions = false) {
  const form = $('#modalForm');
  if (!form?.elements.member_id) return;
  const memberId = form.elements.member_id.value;
  const planId = form.elements.plan_id.value;
  if (refreshPromotions) form.elements.promotion_id.innerHTML = promotionOptions('', memberId, planId);
  const plan = state.plans.find((p) => p.id === Number(planId));
  const promotion = state.promotions.find((p) => p.id === Number(form.elements.promotion_id.value));
  const preview = $('#subscriptionPreview');
  if (!plan || !preview) return;
  const discount = promotion ? promotionValue(promotion, plan) : 0;
  const bonus = promotion?.benefit_type === 'bonus_days' ? promotion.bonus_days : 0;
  const total = promotion?.benefit_type === 'bonus_days' ? plan.price_vnd : plan.price_vnd - discount;
  preview.innerHTML = `Giá gói ${money(plan.price_vnd)}${promotion ? ` · ${esc(promotion.name)}: ${esc(promotionBenefit(promotion))}` : ''} · <strong>Phải thu ${money(total)}</strong> · Hết hạn ${subscriptionEndDate(form.elements.start_date.value, plan.duration_months, bonus)}${memberIsNew(memberId) ? ' · Thành viên mới' : ' · Đã từng đăng ký'}`;
}
function newSubscription(memberId = '', planId = '', promotionId = '') {
  if (!state.members.length) { toast('Chưa có hội viên nào, hãy thêm hội viên trước'); newMember(); return; }
  if (!state.plans.filter((p) => p.is_active).length) { toast('Chưa có gói tập đang mở bán, hãy tạo gói tập trước'); showPage('plans'); newPlan(); return; }
  openModal('Đăng ký gói', `<label>Hội viên<select name="member_id" onchange="updateSubscriptionPreview(true)">${memberOptions(memberId)}</select></label><label>Gói tập<select name="plan_id" onchange="updateSubscriptionPreview(true)">${planOptions(planId)}</select></label><label>Ngày bắt đầu<input name="start_date" type="date" value="${localDateText(new Date())}" onchange="updateSubscriptionPreview()" /></label><label>Khuyến mại (tự chọn ưu đãi tốt nhất)<select name="promotion_id" onchange="updateSubscriptionPreview()">${promotionOptions(promotionId, memberId, planId)}</select></label><p id="subscriptionPreview" class="device-info full"></p>`, async (data) => {
    const created = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), plan_id: Number(data.plan_id), start_date: data.start_date, promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) });
    setTimeout(() => openMemberDetail(created.member_id), 350);
    return created;
  });
  updateSubscriptionPreview(true);
}
function renewSubscription(id) { const s = state.subscriptions.find((x) => x.id === id); openModal('Gia hạn gói', `<label>Gói gia hạn<select name="plan_id">${planOptions(s.plan_id)}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions('', s.member_id, s.plan_id)}</select></label>`, async (data) => { const created = await api(`/api/subscriptions/${id}/renew`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }); setTimeout(() => openMemberDetail(created.member_id || s.member_id), 350); return created; }); }
function changeSubscription(id) { const s = state.subscriptions.find((x) => x.id === id); openModal('Đổi gói', `<label>Gói mới<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions('', ${s?.member_id || 0}, this.value)">${planOptions()}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions('', s?.member_id, s?.plan_id)}</select></label><p class="device-info full">Giá trị phần chưa dùng của gói cũ sẽ được trừ vào hóa đơn gói mới.</p>`, async (data) => { const created = await api(`/api/subscriptions/${id}/change`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }); setTimeout(() => openMemberDetail(created.member_id || s?.member_id), 350); return created; }); }

function newPayment(invoiceId = '') {
  const unpaid = state.invoices.filter((i) => i.debt_vnd > 0);
  if (!unpaid.length) { toast('Hiện không có hóa đơn nào còn công nợ'); return; }
  const invoice = state.invoices.find((item) => item.id === Number(invoiceId)) || unpaid[0];
  openModal('Thu tiền', `<label class="full">Hóa đơn<select name="invoice_id" onchange="refreshVietqr()">${invoiceOptions(invoice?.id || invoiceId)}</select></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money onchange="refreshVietqr()" value="${esc(invoice?.debt_vnd || '')}" required /></label><label>Phương thức<select name="method" onchange="toggleVietqr(this)"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản (quét QR)</option></select></label><p class="device-info full">Có thể thu một phần, phần còn nợ vẫn hiện lại ở bảng công nợ.</p><div id="vietqrBox" class="full"></div><label class="full">Ghi chú<input name="note" /></label>`, async (data) => {
    const payment = await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: Number(data.invoice_id), amount_vnd: Number(data.amount_vnd), method: data.method, note: data.note }) });
    return payment;
  });
}
function refreshVietqr() {
  const method = $('#modalForm')?.elements?.method;
  if (method?.value === 'transfer') toggleVietqr(method);
}
async function toggleVietqr(select) {
  const box = $('#vietqrBox');
  if (!box) return;
  const myVietqrSeq = ++vietqrSeq;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (select.value !== 'transfer') { box.innerHTML = ''; return; }
  const form = select.closest('form');
  const invoiceId = Number(form?.invoice_id?.value || 0);
  const amount = Number(String(form?.amount_vnd?.value || '0').replace(/\D/g, '')) || 0;
  if (!invoiceId || !amount) { box.innerHTML = '<p class="device-info">Chọn hóa đơn và nhập số tiền để hiện mã QR.</p>'; return; }
  box.innerHTML = '<p class="device-info">Đang tạo mã QR…</p>';
  try {
    const qr = await api(`/api/vietqr?invoice_id=${invoiceId}&amount=${amount}`);
    if (myVietqrSeq !== vietqrSeq) return;
    if (!qr.url) { box.innerHTML = '<p class="device-info">Chưa nhập tài khoản VietQR. Vào trang Thanh toán để nhập ngân hàng và số tài khoản.</p>'; return; }
    box.innerHTML = `<div style="text-align:center;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:16px"><img src="${esc(qr.url)}" alt="Mã QR chuyển khoản" style="width:220px;border-radius:14px"><p style="margin:8px 0 0">Khách quét mã này, nội dung <strong>${esc(qr.code)}</strong>. Đang chờ tiền về…</p><p id="vietqrStatus" style="margin:6px 0 0;font-weight:700;color:#059669"></p></div>`;
    vietqrTimer = setInterval(async () => {
      if (myVietqrSeq !== vietqrSeq) { clearInterval(vietqrTimer); vietqrTimer = null; return; }
      try {
        const status = await api(`/api/vietqr/status?invoice_id=${invoiceId}`);
        if (myVietqrSeq !== vietqrSeq) return;
        const statusEl = $('#vietqrStatus');
        if (status.cancelled) {
          clearInterval(vietqrTimer);
          vietqrTimer = null;
          if (statusEl) statusEl.textContent = 'Hóa đơn đã hủy — không thu QR cho hóa đơn này nữa, khách đã chuyển thì hoàn lại.';
          toast('Hóa đơn đã hủy, không thu QR nữa', true);
          await loadAll();
          return;
        }
        if (status.paid && status.fully_paid) {
          clearInterval(vietqrTimer);
          vietqrTimer = null;
          if (statusEl) statusEl.textContent = status.amount
            ? `Đã nhận ${status.amount.toLocaleString('vi-VN')}đ — thanh toán thành công!`
            : 'Hóa đơn đã thanh toán đủ!';
          toast('Đã nhận tiền, hóa đơn đã thanh toán');
          await loadAll();
          closeModal();
        } else if (status.paid) {
          // Nhận một phần: giữ khung + tiếp tục chờ phần còn lại, không
          // báo đã thanh toán đủ khi hóa đơn còn nợ.
          if (statusEl) statusEl.textContent = `Đã nhận một phần, còn nợ ${(status.debt_vnd || 0).toLocaleString('vi-VN')}đ — đang chờ tiếp…`;
        }
      } catch { /* chưa có tiền thì chờ tiếp */ }
    }, 5000);
  } catch { if (myVietqrSeq === vietqrSeq) box.innerHTML = '<p class="device-info">Không tạo được mã QR, thử lại sau.</p>'; }
}
async function saveVietqr() {
  const payload = { bank: $('#vietqrBank').value.trim(), account: $('#vietqrAccount').value.trim(), account_name: $('#vietqrName').value.trim(), sepay_token: $('#vietqrSepay').value.trim() };
  try {
    state.vietqr = await api('/api/settings/vietqr', { method: 'PUT', body: JSON.stringify(payload) });
    state.vietqrSettings = state.vietqr;
    ['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => { const el = $(sel); if (el) delete el.dataset.dirty; });
    $('#vietqrSepay').value = '';
    fillVietqrForm();
    toast('Đã lưu thông tin VietQR');
  } catch (error) { toast(error.message, true); }
}
function fillVietqrForm() {
  const v = state.vietqrSettings || state.vietqr || {};
  const dirty = ['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].some((sel) => $(sel)?.dataset?.dirty);
  if (!dirty) {
    if ($('#vietqrBank')) $('#vietqrBank').value = v.bank || '';
    if ($('#vietqrAccount')) $('#vietqrAccount').value = v.account || '';
    if ($('#vietqrName')) $('#vietqrName').value = v.account_name || '';
  }
  const badgeEl = $('#vietqrConfigBadge');
  if (badgeEl) {
    const configured = Boolean(v.bank && v.account);
    badgeEl.textContent = configured ? `${v.bank} · ${v.account}` : 'Chưa cấu hình';
    badgeEl.className = `badge ${configured ? 'active' : 'partial'}`;
  }
}
function renderBell() {
  const items = state.notifications || [];
  const badgeEl = $('#bellBadge');
  if (badgeEl) { badgeEl.textContent = items.length; badgeEl.classList.toggle('hidden', items.length === 0); }
  const panel = $('#bellPanel');
  if (panel) panel.innerHTML = items.length ? items.map((item) => `<button class="bell-item" onclick="openNotification(${item.member_id || 0}, '${item.page}')"><strong>${esc(item.title)}</strong><small>${esc(item.detail)}</small></button>`).join('') : '<p class="bell-empty">Không có thông báo mới.</p>';
}
function toggleBell(event) {
  event.stopPropagation();
  $('#bellPanel').classList.toggle('hidden');
}
document.addEventListener('click', (event) => {
  const panel = $('#bellPanel');
  if (panel && !panel.classList.contains('hidden') && !event.target.closest('.bell-wrap')) panel.classList.add('hidden');
});
function openNotification(memberId, page) {
  $('#bellPanel').classList.add('hidden');
  if (memberId) { openMemberDetail(memberId); return; }
  showPage(page);
}
function newCheckin(memberId = '') {
  if (!state.members.length) { toast('Chưa có hội viên để check-in'); return; }
  openModal('Check-in', `<label>Hội viên<select name="member_id">${memberOptions(memberId)}</select></label><label>Nguồn<select name="source"><option value="manual">Thủ công</option><option value="face">Quét mặt</option></select></label><p class="device-info full">Máy quét tự ghi lượt quét, không cần bấm ở đây. Chọn Thủ công khi tự bấm check-in cho khách; chỉ chọn Quét mặt khi ghi lại một lượt quét từ máy.</p>`, async (data) => {
    const checkin = await api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), source: data.source }) });
    setTimeout(() => showScanToast({
      id: `manual-in-${checkin.id}`,
      member_id: checkin.member_id,
      member_code: checkin.member_code,
      member_name: checkin.member_name,
      member_avatar: checkin.member_avatar,
      occurred_at: checkin.checkin_at,
      checkin_at: checkin.checkin_at,
      source: checkin.source || 'manual',
      result: 'checkin',
    }), 120);
    return checkin;
  });
}
async function checkout(id) {
  let done;
  try { done = await api(`/api/checkins/${id}/checkout`, { method: 'POST', body: '{}' }); }
  catch (error) { toast(error.message, true); return; }
  await loadAll(true);
  showScanToast({
    id: `manual-out-${id}-${Date.now()}`,
    member_id: done.member_id,
    member_code: done.member_code,
    member_name: done.member_name,
    member_avatar: done.member_avatar,
    occurred_at: done.checkout_at,
    checkin_at: done.checkin_at,
    checkout_at: done.checkout_at,
    source: 'manual',
    result: 'checkout',
  });
}

function setMemberFilter(filter) {
  state.memberFilter = filter;
  document.querySelectorAll('#memberFilters button').forEach((item) => item.classList.toggle('active', item.dataset.filter === filter));
  showPage('members');
  renderMembers();
}

function memberDebtInvoice(memberId) {
  return state.invoices.find((invoice) => invoice.member_id === memberId && invoice.debt_vnd > 0);
}

function subscriptionDebtInvoice(subscriptionId) {
  return state.invoices.find((invoice) => invoice.subscription_id === subscriptionId && invoice.debt_vnd > 0);
}

function quickPayMember(memberId) {
  const invoice = memberDebtInvoice(memberId);
  if (!invoice) { toast('Hội viên không còn công nợ'); return; }
  newPayment(invoice.id);
}

function quickPaySubscription(subscriptionId) {
  const invoice = subscriptionDebtInvoice(subscriptionId);
  if (!invoice) { toast('Đăng ký này không còn công nợ'); return; }
  newPayment(invoice.id);
}

function quickCheckinMember(memberId) {
  const open = state.checkins.find((checkin) => checkin.member_id === memberId && !checkin.checkout_at);
  if (open) { checkout(open.id); return; }
  const member = state.members.find((m) => m.id === memberId);
  if (member?.status === 'locked') { toast('Hội viên đang tạm khóa'); openMemberDetail(memberId); return; }
  if (member && !member.active_subscription && member.status !== 'trial') { toast('Hội viên chưa có gói hợp lệ, đăng ký gói trước'); newSubscription(memberId); return; }
  newCheckin(memberId);
}

function setCheckinFilter(filter) {
  state.checkinFilter = filter;
  document.querySelectorAll('#checkinFilters button').forEach((item) => item.classList.toggle('active', item.dataset.filter === filter));
  showPage('checkins');
  renderCheckins();
}

function openPlanMembers(planId) {
  const plan = state.plans.find((p) => p.id === planId);
  const subs = state.subscriptions.filter((s) => s.plan_id === planId);
  const rows = subs.map((s) => `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, `${s.start_date} → ${s.end_date}`)}<div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${s.member_id})">Hồ sơ</button><button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${s.id})">Gia hạn</button></div></div>`).join('') || '<p class="empty-state">Chưa có hội viên dùng gói này.</p>';
  openModal(`Hội viên dùng gói ${plan?.name || ''}`, `<div class="list full">${rows}</div>`, async () => {}, false);
}

function openPromotionUsage(promotionId) {
  const promotion = state.promotions.find((p) => p.id === promotionId);
  const subs = state.subscriptions.filter((s) => s.promotion_id === promotionId);
  const rows = subs.map((s) => `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, s.plan_name)}<button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${s.member_id})">Hồ sơ</button></div>`).join('') || '<p class="empty-state">Chưa có lượt dùng khuyến mại này.</p>';
  openModal(`Lượt dùng: ${promotion?.name || ''}`, `<div class="list full">${rows}</div>`, async () => {}, false);
}

async function openMemberDetail(memberId) {
  const detail = await api(`/api/members/${memberId}/detail`);
  const m = detail.member;
  const sub = m.active_subscription;
  const isTrainer = state.user?.role === 'trainer';
  const debtInvoice = (detail.invoices || []).find((invoice) => invoice.debt_vnd > 0);
  const recentCheckins = detail.checkins.slice(0, 5).map((c) => `<div class="list-item"><span>${esc(c.checkin_at)} → ${esc(c.checkout_at || 'Đang trong phòng')}</span><span class="badge ${c.source === 'face' ? 'frozen' : 'partial'}">${c.source === 'face' ? 'Quét mặt' : 'Thủ công'}</span></div>`).join('') || '<p class="empty-state">Chưa có lịch sử ra vào.</p>';
  const recentPayments = (detail.payments || []).slice(0, 5).map((p) => `<div class="list-item"><span>${esc(p.paid_at)}</span><strong>${money(p.amount_vnd)}</strong></div>`).join('') || '<p class="empty-state">Chưa có thanh toán.</p>';
  const subscriptionList = detail.subscriptions.map((s) => `<div class="list-item"><div><strong>${esc(s.plan_name)}</strong><br><small class="text-muted">${esc(s.start_date)} → ${esc(s.end_date)} · ${s.start_date > localDateText(new Date()) ? 'xếp hàng' : esc(statusText[s.status] || s.status)}</small><br><span class="promo-chip${s.promotion_name ? '' : (s.missed_promotions?.length ? ' missed' : '')}">${s.promotion_name ? `${ICONS.tag} Ngày khuyến mại: ${esc(s.promotion_name)}${s.bonus_days_applied ? ` · +${s.bonus_days_applied} ngày tập` : ''}` : (s.missed_promotions?.length ? `${ICONS.alert} Ngày có khuyến mại nhưng chưa áp dụng: ${esc(s.missed_promotions.join(', '))}` : 'Ngày thường · không có khuyến mại')}</span></div><div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${s.id})">Gia hạn</button><button class="secondary small-btn" type="button" onclick="closeModal(); changeSubscription(${s.id})">Đổi gói</button></div></div>`).join('') || '<p class="empty-state">Chưa đăng ký gói.</p>';
  const invoiceList = (detail.invoices || []).map((invoice) => `<div class="list-item"><div><strong>${esc(invoice.code)}</strong><br><small class="text-muted">Tổng ${money(invoice.total_vnd)} · Đã trả ${money(invoice.paid_vnd)}${invoice.debt_vnd <= 0 && invoice.last_paid_at ? ` · Đã thanh toán ngày ${esc(String(invoice.last_paid_at).slice(0, 10))}` : invoice.paid_vnd > 0 && invoice.last_paid_at ? ` · Trả gần nhất ${esc(String(invoice.last_paid_at).slice(0, 10))}` : ''}</small></div><div class="actions"><span class="${invoice.debt_vnd > 0 ? 'text-danger' : 'text-muted'}">${money(invoice.debt_vnd)}</span>${invoice.debt_vnd > 0 ? `<button class="primary small-btn" type="button" onclick="closeModal(); newPayment(${invoice.id})">Thu tiền</button>` : ''}</div></div>`).join('') || '<p class="empty-state">Chưa có hóa đơn.</p>';
  const faceList = detail.face_events.slice(0, 5).map((event) => `<div class="list-item"><span>${esc(event.occurred_at)}</span><span class="badge ${event.result === 'rejected' ? 'expired' : 'active'}">${event.result === 'rejected' ? 'Bị từ chối' : 'Đã nhận'}</span></div>`).join('') || '<p class="empty-state">Chưa có lượt quét mặt.</p>';
  const attendance = detail.attendance || { total_days: 0, total_visits: 0, days_this_month: 0, visits_this_month: 0, current_streak_days: 0, dates: [] };
  const attendanceList = attendance.dates.slice(0, 14).map((item) => `<div class="list-item"><span><strong>${esc(item.day)}</strong></span><span>${item.visits} lượt · vào ${esc(String(item.first_in).slice(11, 16))}${item.last_out ? ` · ra ${esc(String(item.last_out).slice(11, 16))}` : ' · đang trong phòng'}</span></div>`).join('') || '<p class="empty-state">Chưa có ngày đi tập.</p>';
  const measurements = detail.measurements || [];
  const salesList = (detail.sales || []).map((item) => `<div class="list-item"><span>${esc(item.product_name)} × ${item.quantity}</span><strong>${money(item.total_vnd)}</strong></div>`).join('') || '<p class="empty-state">Chưa mua hàng.</p>';
  const measurementList = measurements.slice(0, 6).map((item, index) => {
    const prev = measurements[index + 1];
    const diff = prev && item.weight_kg && prev.weight_kg ? ` (${Number(item.weight_kg) - Number(prev.weight_kg) >= 0 ? '+' : ''}${(Number(item.weight_kg) - Number(prev.weight_kg)).toFixed(1)}kg)` : '';
    return `<div class="list-item"><span><strong>${esc(item.measured_on)}</strong></span><span>${item.weight_kg ? `${item.weight_kg}kg${diff}` : ''}${item.bmi ? ` · BMI ${item.bmi}` : ''}${item.body_fat_percent ? ` · mỡ ${item.body_fat_percent}%` : ''}</span></div>`;
  }).join('') || '<p class="empty-state">Chưa có chỉ số cơ thể.</p>';
  openModal('Hồ sơ hội viên', `
    <div class="member-detail full">
      <div class="member-detail-head">
        ${avatarHtml(m.full_name, m.avatar_path, 'member-avatar large')}
        <div>
          <strong>${esc(m.full_name)}</strong> ${badge(m.status)}
          <p>${esc(m.code)} · ${esc(m.phone)} · ${esc(m.face_status)}${m.email ? ` · ${esc(m.email)}` : ''}</p>
        </div>
      </div>
      <div class="profile-stats">
        <div class="profile-stat"><span>Gói hiện tại</span><strong>${sub ? esc(sub.plan_name) : 'Chưa có'}</strong></div>
        <div class="profile-stat"><span>Còn lại</span><strong>${sub ? esc(memberRemaining(m)) : '—'}</strong></div>
        <div class="profile-stat"><span>Hết hạn</span><strong>${sub ? esc(sub.end_date) : '—'}</strong></div>
        <div class="profile-stat debt"><span>Công nợ</span><strong>${isTrainer ? '—' : money(m.debt_vnd || 0)}</strong></div>
      </div>
      <div class="actions">
        <button class="primary small-btn" type="button" onclick="closeModal(); newSubscription(${m.id})">Đăng ký / gia hạn gói</button>
        ${isTrainer ? '' : `<button class="secondary small-btn" type="button" onclick="closeModal(); ${debtInvoice ? `newPayment(${debtInvoice.id})` : `toast('Hội viên không còn công nợ')`}">Thu tiền</button>`}
        <button class="secondary small-btn" type="button" onclick="closeModal(); ${detail.open_checkin ? `checkout(${detail.open_checkin.id})` : `quickCheckinMember(${m.id})`}">${detail.open_checkin ? 'Check-out' : 'Check-in'}</button>
        <button class="secondary small-btn" type="button" onclick="showFaceEnroll(state.members.find((x) => x.id === ${m.id}))">Đăng ký mặt</button>
        ${sub ? '' : `<button class="secondary small-btn" type="button" onclick="startTrialPrompt(${m.id})">Cho tập thử</button>`}
        <button class="secondary small-btn" type="button" onclick="addMeasurementPrompt(${m.id})">Nhập chỉ số</button>
        <button class="secondary small-btn" type="button" onclick="editMember(${m.id})">Sửa hồ sơ</button>
      </div>
      <div class="grid two">
        <div><h4>Gói đã đăng ký</h4><div class="list">${subscriptionList}</div></div>
        ${isTrainer ? '' : `<div><h4>Hóa đơn / công nợ</h4><div class="list">${invoiceList}</div></div>`}
        <div><h4>Ra vào gần đây</h4><div class="list">${recentCheckins}</div></div>
        ${isTrainer ? '' : `<div><h4>Thanh toán gần đây</h4><div class="list">${recentPayments}</div></div>`}
        ${isTrainer ? '' : `<div><h4>Mua hàng gần đây</h4><div class="list">${salesList}</div></div>`}
        <div><h4>Quét mặt gần đây</h4><div class="list">${faceList}</div></div>
        <div><h4>Ngày đi tập</h4><p style="margin:0 0 8px;font-size:13px;color:var(--muted)">Đã đi <strong>${attendance.total_days} ngày</strong> (${attendance.total_visits} lượt) · Tháng này ${attendance.days_this_month} ngày · Chuỗi ${attendance.current_streak_days} ngày${attendance.last_checkin_at ? ` · Cuối ${esc(String(attendance.last_checkin_at).slice(0, 16))}` : ''}</p><div class="list">${attendanceList}</div></div>
        <div><h4>Chỉ số cơ thể</h4><div class="list">${measurementList}</div></div>
      </div>
    </div>`, async () => {}, false);
  document.querySelector('.modal-card')?.classList.add('wide');
}

function enterApp() {
  $('#loginView').classList.add('hidden');
  $('#appView').classList.remove('hidden');
  if (state.user) {
    const rText = roleLabel[state.user.role] || state.user.role;
    const displayName = state.user.full_name || state.user.username;
    $('#userInfo').textContent = displayName === rText ? `${displayName} (@${state.user.username})` : `${displayName} · ${rText}`;
  } else {
    $('#userInfo').textContent = '';
  }
  applyRoleVisibility();
  showPage('dashboard');
  loadAll().catch((error) => { toast(error.message, true); if (error.message === 'Chưa đăng nhập') logout(); });
}

function logout() {
  if (state.token) api('/api/logout', { method: 'POST', body: '{}' }).catch(() => {});
  state.token = '';
  state.user = null;
  localStorage.removeItem('qlgym_token');
  localStorage.removeItem('qlgym_user');
  $('#appView').classList.add('hidden');
  $('#loginView').classList.remove('hidden');
}

$('#loginForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target).entries());
  try {
    const result = await api('/api/login', { method: 'POST', body: JSON.stringify(data) });
    state.token = result.token; state.user = result.user;
    localStorage.setItem('qlgym_token', state.token); localStorage.setItem('qlgym_user', JSON.stringify(state.user));
    enterApp();
  } catch (error) { toast(error.message, true); }
});
document.querySelectorAll('.nav').forEach((btn) => btn.addEventListener('click', () => showPage(btn.dataset.page)));
$('#refreshBtn').addEventListener('click', () => loadAll().then(() => toast('Đã cập nhật dữ liệu mới nhất')).catch((e) => toast(e.message, true)));
$('#closeShopBtn').addEventListener('click', async () => {
  const inside = state.checkins.filter((c) => !c.checkout_at).length;
  if (!confirm(`Đóng cửa sẽ check-out tất cả ${inside} người còn trong phòng rồi tắt ứng dụng. Mai mở lại bằng run.bat.`)) return;
  const result = await api('/api/shutdown', { method: 'POST', body: '{}' });
  document.body.innerHTML = `<div style="min-height:100vh;display:grid;place-items:center;background:#0b1120;color:#f8fafc;font-family:inherit;text-align:center;padding:24px"><div style="background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:24px;padding:36px 42px;max-width:460px"><h2 style="font-size:26px;margin:0 0 10px">Đã đóng cửa phòng tập</h2><p style="color:#94a3b8;margin:0;line-height:1.6">Đã tự động check-out <strong>${result.closed}</strong> hội viên còn trong phòng.<br>Ngày mai mở lại ứng dụng bằng <strong>run.bat</strong>.</p></div></div>`;
});
$('#quickMemberBtn').addEventListener('click', () => { showPage('members'); newMember(); });
$('#quickSubscriptionBtn').addEventListener('click', () => { newSubscription(); });
$('#quickCheckinBtn').addEventListener('click', () => { showPage('checkins'); newCheckin(); });
$('#quickPaymentBtn').addEventListener('click', () => { showPage('payments'); newPayment(); });
$('#logoutBtn').addEventListener('click', logout);
$('#modalClose').addEventListener('click', closeModal);
$('#modal').addEventListener('click', (event) => { if (event.target.id === 'modal') closeModal(); });
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    if (!$('#scanToast').classList.contains('hidden')) { dismissScanToast(); return; }
    if (!$('#modal').classList.contains('hidden')) closeModal();
    $('#bellPanel')?.classList.add('hidden');
    $('#globalSearchResults')?.classList.add('hidden');
  } else if (event.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName || '') && !$('#appView').classList.contains('hidden')) {
    event.preventDefault();
    $('#globalSearch')?.focus();
  }
});

let memberSearchTimer = null;
$('#memberSearch').addEventListener('input', () => { clearTimeout(memberSearchTimer); memberSearchTimer = setTimeout(() => loadAll().catch((e) => toast(e.message, true)), 300); });
document.querySelectorAll('#memberFilters button').forEach((btn) => btn.addEventListener('click', () => {
  state.memberFilter = btn.dataset.filter;
  document.querySelectorAll('#memberFilters button').forEach((item) => item.classList.toggle('active', item === btn));
  renderMembers();
}));
document.querySelectorAll('#checkinFilters button').forEach((btn) => btn.addEventListener('click', () => setCheckinFilter(btn.dataset.filter)));

let globalSearchTimer = null;
let globalSearchResults = [];
let globalSearchQuery = '';
let globalSearchSeq = 0;
let globalSearchResultsQuery = '';
function renderGlobalSearchResults() {
  const box = $('#globalSearchResults');
  if (!globalSearchResults.length) {
    if (globalSearchQuery) {
      box.innerHTML = `<div class="global-search-item">Không tìm thấy hội viên nào cho "${esc(globalSearchQuery)}"</div>`;
      box.classList.remove('hidden');
    } else {
      box.classList.add('hidden');
      box.innerHTML = '';
    }
    return;
  }
  box.innerHTML = globalSearchResults.map((m) => `<button type="button" class="global-search-item" onclick="selectGlobalSearchMember(${m.id})">${memberCell(m.full_name, m.code, m.avatar_path, m.phone)}</button>`).join('');
  box.classList.remove('hidden');
}
function selectGlobalSearchMember(memberId) {
  $('#globalSearchResults').classList.add('hidden');
  $('#globalSearch').value = '';
  globalSearchQuery = '';
  globalSearchResultsQuery = '';
  globalSearchSeq++;
  openMemberDetail(memberId);
}
$('#globalSearch').addEventListener('input', (event) => {
  const query = event.target.value.trim();
  globalSearchQuery = query;
  const mySearchSeq = ++globalSearchSeq;
  globalSearchResultsQuery = '';
  clearTimeout(globalSearchTimer);
  if (!query) { globalSearchResults = []; renderGlobalSearchResults(); return; }
  globalSearchTimer = setTimeout(async () => {
    try {
      const results = (await api(`/api/members?q=${encodeURIComponent(query)}`)).slice(0, 8);
      if (mySearchSeq !== globalSearchSeq) return;
      globalSearchResults = results;
      globalSearchResultsQuery = query;
      renderGlobalSearchResults();
    } catch (error) { if (mySearchSeq === globalSearchSeq) toast(error.message, true); }
  }, 250);
});
$('#globalSearch').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && globalSearchResults.length && globalSearchResultsQuery === globalSearchQuery) selectGlobalSearchMember(globalSearchResults[0].id);
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.global-search')) $('#globalSearchResults').classList.add('hidden');
});
['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => $(sel)?.addEventListener('input', (event) => { event.target.dataset.dirty = '1'; }));
$('#dahahiForm').addEventListener('input', (event) => { event.currentTarget.dataset.dirty = '1'; });
$('#dahahiForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  data.enabled = form.elements.enabled.checked;
  data.poll_minutes = Number(data.poll_minutes || 10);
  try {
    state.dahahiSettings = await api('/api/settings/dahahi', { method: 'PUT', body: JSON.stringify(data) });
    delete form.dataset.dirty;
    renderKiosk();
    toast('Đã lưu kết nối DAHAHI');
  } catch (error) { toast(error.message, true); }
});
$('#simulateScanBtn').addEventListener('click', async () => {
  const member = state.members.find((m) => m.id === Number($('#simulateMember').value));
  if (!member) { toast('Chưa có hội viên để quét thử'); return; }
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: member.face_code || member.code }) });
  await pollFaceEvents();
});
$('#simulateCheckoutBtn')?.addEventListener('click', async () => {
  const member = state.members.find((m) => m.id === Number($('#simulateMember').value));
  if (!member) { toast('Chưa có hội viên để quét thử'); return; }
  const open = (state.checkins || []).find((c) => c.member_id === member.id && !c.checkout_at);
  if (!open) {
    try {
      await api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: member.id, source: 'face' }) });
    } catch (error) {
      toast(error.message, true);
      return;
    }
  }
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: member.face_code || member.code, direction: 'checkout' }) });
  await pollFaceEvents();
});
$('#simulateUnknownBtn').addEventListener('click', async () => {
  const code = `FACE-${Math.floor(1000 + Math.random() * 9000)}`;
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code }) });
  await pollFaceEvents();
});
let cameraStream = null;
let cameraGen = 0;
$('#openCameraBtn').addEventListener('click', async () => {
  if (cameraStream) { $('#cameraBox').classList.remove('hidden'); return; }
  const myCameraGen = ++cameraGen;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true });
    if (myCameraGen !== cameraGen) { stream.getTracks().forEach((track) => track.stop()); return; }
    cameraStream = stream;
    $('#cameraVideo').srcObject = cameraStream;
    $('#cameraBox').classList.remove('hidden');
  } catch {
    if (myCameraGen === cameraGen) toast('Không mở được camera. Kiểm tra quyền camera của trình duyệt.');
  }
});
$('#closeCameraBtn').addEventListener('click', () => {
  cameraGen++;
  cameraStream?.getTracks().forEach((track) => track.stop());
  cameraStream = null;
  $('#cameraBox').classList.add('hidden');
});
$('#captureScanBtn').addEventListener('click', async () => {
  const video = $('#cameraVideo');
  if (!video.videoWidth) { toast('Camera chưa sẵn sàng'); return; }
  const canvas = document.createElement('canvas');
  canvas.width = 320; canvas.height = 240;
  canvas.getContext('2d').drawImage(video, 0, 0, 320, 240);
  const image = canvas.toDataURL('image/jpeg', 0.8);
  const member = state.members.find((m) => m.id === Number($('#simulateMember').value));
  const code = member ? (member.face_code || member.code) : `FACE-${Math.floor(1000 + Math.random() * 9000)}`;
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code, attenImage: image }) });
  await pollFaceEvents();
});
$('#dahahiSyncBtn').addEventListener('click', async () => {
  try {
    const result = await api('/api/dahahi/sync', { method: 'POST', body: '{}' });
    await loadAll();
    toast(result.status || 'Đã đồng bộ DAHAHI');
  } catch (error) { toast(error.message, true); }
});
let checkinSearchTimer = null;
$('#checkinSearch').addEventListener('input', () => { clearTimeout(checkinSearchTimer); checkinSearchTimer = setTimeout(() => loadAll().catch((e) => toast(e.message, true)), 300); });
$('#newMemberBtn').addEventListener('click', newMember);
$('#newPlanBtn').addEventListener('click', newPlan);
$('#newPromotionBtn').addEventListener('click', newPromotion);
$('#newSubscriptionBtn').addEventListener('click', () => newSubscription());
$('#newPaymentBtn').addEventListener('click', () => newPayment());
$('#newCheckinBtn').addEventListener('click', () => newCheckin());
$('#newProductBtn').addEventListener('click', newProduct);
$('#newSaleBtn').addEventListener('click', () => newSale());
$('#newExpenseBtn').addEventListener('click', newExpense);
$('#newUserBtn').addEventListener('click', newUser);
function setReportRange(kind) {
  const form = $('#reportForm');
  const now = new Date();
  const iso = (d) => localDateText(d);
  if (kind === 'today') { form.elements.from.value = iso(now); form.elements.to.value = iso(now); }
  if (kind === 'month') { form.elements.from.value = iso(new Date(now.getFullYear(), now.getMonth(), 1)); form.elements.to.value = iso(now); }
  if (kind === 'year') { form.elements.from.value = iso(new Date(now.getFullYear(), 0, 1)); form.elements.to.value = iso(now); }
  form.requestSubmit();
}
$('#reportForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target).entries());
  try {
    state.report = await api(`/api/reports?from=${encodeURIComponent(data.from || '')}&to=${encodeURIComponent(data.to || '')}`);
    renderReports();
  } catch (error) { toast(error.message, true); }
});
setInterval(() => {
  if (typeof document !== 'undefined' && document.hidden) return;
  pollFaceEvents().catch(() => {});
}, 2500);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state.token) pollFaceEvents().catch(() => {});
});
setInterval(async () => {
  if (!state.token || (typeof document !== 'undefined' && document.hidden)) return;
  try {
    state.notifications = await api('/api/notifications');
    renderBell();
  } catch { /* giữ chuông cũ */ }
}, 60000);
if (state.token) enterApp();
