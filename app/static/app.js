const state = {
  token: localStorage.getItem('qlgym_token') || '',
  user: JSON.parse(localStorage.getItem('qlgym_user') || 'null'),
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
};

const $ = (selector) => document.querySelector(selector);
let vietqrTimer = null;
const money = (value) => `${Number(value || 0).toLocaleString('vi-VN')}đ`;
const statusText = { active: 'Đang tập', pending: 'Sắp bắt đầu', frozen: 'Đang bảo lưu', expired: 'Hết hạn', locked: 'Tạm khóa', trial: 'Tập thử', booked: 'Đã đặt chỗ', waitlist: 'Danh sách chờ', attended: 'Đã tham gia', scheduled: 'Đã hẹn', completed: 'Đã dạy', no_show: 'Vắng mặt', paid: 'Đã thanh toán', partial: 'Thanh toán một phần', unpaid: 'Chưa thanh toán', changed: 'Đã đổi gói', cancelled: 'Đã hủy' };
const pageMeta = {
  kiosk: ['Điểm danh tự động', 'Hội viên đến quét mặt là xong, màn hình hiện đúng người và thông tin.'],
  dashboard: ['Tổng quan', 'Theo dõi nhanh tình hình phòng tập hôm nay.'],
  members: ['Hội viên', 'Thêm, sửa, tìm kiếm và theo dõi trạng thái hội viên.'],
  plans: ['Gói tập', 'Quản lý giá, thời hạn và số buổi của từng gói.'],
  promotions: ['Khuyến mại', 'Set chương trình theo ngày, giảm giá hoặc tặng thêm gói tập.'],
  subscriptions: ['Đăng ký gói', 'Đăng ký, gia hạn, đổi gói và xem lịch sử.'],
  payments: ['Thanh toán', 'Thu tiền, theo dõi hóa đơn và công nợ.'],
  checkins: ['Điểm danh', 'Check-in/check-out và lịch sử ra vào.'],
  pt: ['PT & lịch tập', 'Huấn luyện viên, lịch hẹn và hoa hồng buổi dạy.'],
  classes: ['Lớp học', 'Lịch lớp, đặt chỗ và danh sách chờ khi lớp đầy.'],
  pos: ['Bán hàng', 'Bán nước, sản phẩm tại quầy và theo dõi tồn kho.'],
  reports: ['Báo cáo', 'Doanh thu, chi phí, lợi nhuận, giờ cao điểm và hội viên lâu chưa đến.'],
  users: ['Tài khoản', 'Phân quyền Admin, nhân viên, PT và nhật ký thao tác.'],
};

function toast(message, error = false) {
  const el = $('#toast');
  el.textContent = message;
  el.className = `toast${error ? ' error' : ''}`;
  setTimeout(() => el.classList.add('hidden'), 3200);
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

function table(el, headers, rows) {
  el.innerHTML = `<thead><tr>${headers.map((h) => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td colspan="${headers.length}">Chưa có dữ liệu</td></tr>`}</tbody>`;
}

function avatarHtml(name, avatar, cls = 'member-avatar') {
  return `<span class="${cls}">${avatar ? `<img src="${esc(avatar)}" alt="" />` : esc(initials(name || '?'))}</span>`;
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

async function loadAll() {
  const isTrainer = state.user?.role === 'trainer';
  const isAdmin = state.user?.role === 'admin';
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
  if (state.lastFaceEventId === null) state.lastFaceEventId = faceEvents[0]?.id || 0;
  renderAll();
}

async function renderDashboard() {
  const data = await api('/api/dashboard');
  const stats = [
    ['Đang tập', data.active_members, "setMemberFilter('active')"],
    ['Đang trong phòng', data.inside_now, "setCheckinFilter('inside')"],
    ['Vào hôm nay', data.checkins_today, "setCheckinFilter('today')"],
    ['Sắp hết hạn', data.expiring_soon.length, ""],
    ['Doanh thu hôm nay', money(data.revenue_today_vnd), "showPage('payments')"],
    ['Doanh thu tháng', money(data.revenue_month_vnd), "showPage('payments')"],
  ];
  $('#statGrid').innerHTML = stats.map(([label, value, action]) => `<article class="stat clickable" onclick="${action}"><span>${label}</span><strong>${value}</strong></article>`).join('');
  $('#expiringList').innerHTML = data.expiring_soon.length ? data.expiring_soon.map((item) => `<div class="list-item">${memberCell(item.member_name, item.member_code, item.member_avatar, `${item.plan_name} · ${item.reminder_tier}`)}<div class="actions"><span>Hết hạn ${esc(item.end_date)}${item.bonus_days_applied ? ` (đã gồm +${item.bonus_days_applied} ngày KM)` : ''}</span><button class="secondary small-btn" onclick="openMemberDetail(${item.member_id})">Hồ sơ</button><button class="primary small-btn" onclick="renewSubscription(${item.id})">Gia hạn</button></div></div>`).join('') : '<p>Không có gói sắp hết hạn trong 30 ngày.</p>';
}

function renderActionList() {
  const el = $('#actionList');
  if (!el) return;
  const debtMembers = state.members.filter((m) => Number(m.debt_vnd || 0) > 0).slice(0, 3);
  const facePending = state.members.filter((m) => !m.face_seen).slice(0, 3);
  const unknownFaces = state.faceEvents.filter((event) => event.result === 'rejected' && !event.member_id && event.external_member_id).slice(0, 3);
  const expired = state.members.filter((m) => m.status === 'expired').slice(0, 3);
  const items = [
    ...debtMembers.map((m) => `<div class="list-item">${memberCell(m.full_name, m.code, m.avatar_path, `Nợ ${money(m.debt_vnd)}`)}<button class="primary small-btn" onclick="quickPayMember(${m.id})">Thu tiền</button></div>`),
    ...expired.map((m) => `<div class="list-item">${memberCell(m.full_name, m.code, m.avatar_path, 'Hết hạn')}<button class="secondary small-btn" onclick="newSubscription(${m.id})">Đăng ký lại</button></div>`),
    ...facePending.map((m) => `<div class="list-item">${memberCell(m.full_name, m.code, m.avatar_path, 'Chờ quét mặt')}<button class="secondary small-btn" onclick="showFaceEnroll(state.members.find((x) => x.id === ${m.id}))">Quét mặt</button></div>`),
    ...unknownFaces.map((event) => `<div class="list-item"><div><strong>Mặt mới: ${esc(event.external_member_id)}</strong><br><small>${esc(event.occurred_at)}</small></div><button class="secondary small-btn" onclick="showPage('checkins')">Gắn hội viên</button></div>`),
  ];
  el.innerHTML = items.length ? items.join('') : '<p>Không có việc cần xử lý.</p>';
}

function renderMembers() {
  const members = state.members.filter((m) => {
    if (state.memberFilter === 'debt') return Number(m.debt_vnd || 0) > 0;
    if (state.memberFilter === 'face_pending') return !m.face_seen;
    if (state.memberFilter === 'face_seen') return Boolean(m.face_seen);
    if (state.memberFilter === 'all') return true;
    return m.status === state.memberFilter;
  });
  table($('#membersTable'), ['Hội viên', 'Điện thoại', 'Dịch vụ', 'Còn lại', 'Ngày bắt đầu', 'Hết hạn', 'Ngày tập', 'Công nợ', 'Trạng thái', 'Thao tác'], members.map((m) => `
    <tr>
      <td>${memberCellButton(m.full_name, m.code, m.avatar_path, `Mặt: ${m.face_code || m.code} · ${m.face_status || 'Chờ quét mặt'}`, m.id)}</td>
      <td>${esc(m.phone)}<br><small>${esc(m.email || '')}</small></td>
      <td>${m.active_subscription ? esc(m.active_subscription.plan_name) : 'Chưa có gói'}${m.active_subscription?.promotion_name ? `<br><small>🎁 ${esc(m.active_subscription.promotion_name)}${m.active_subscription.bonus_days_applied ? ` (+${m.active_subscription.bonus_days_applied} ngày)` : ''}</small>` : ''}</td>
      <td>${esc(memberRemaining(m))}</td>
      <td>${esc(m.active_subscription?.start_date || '')}</td>
      <td>${esc(m.active_subscription?.end_date || '')}${m.active_subscription?.bonus_days_applied ? `<br><small>đã gồm +${m.active_subscription.bonus_days_applied} ngày KM</small>` : ''}</td>
      <td>${m.workout_days_total || 0} ngày<br><small>${m.last_checkin_at ? `Lần cuối ${esc(String(m.last_checkin_at).slice(0, 10))}` : 'Chưa đi tập'}</small></td>
      <td>${money(m.debt_vnd || 0)}</td>
      <td>${badge(m.status)}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${m.id})">Hồ sơ</button><button class="secondary small-btn" onclick="newSubscription(${m.id})">Đăng ký</button><button class="secondary small-btn" onclick="quickPayMember(${m.id})">Thu tiền</button><button class="secondary small-btn" onclick="quickCheckinMember(${m.id})">${state.checkins.some((c) => c.member_id === m.id && !c.checkout_at) ? 'Check-out' : 'Check-in'}</button><button class="secondary small-btn" onclick="editMember(${m.id})">Sửa</button><button class="danger small-btn" onclick="deleteMember(${m.id})">Xóa</button></div></td>
    </tr>`));
}

function renderPlans() {
  table($('#plansTable'), ['Gói tập', 'Giá', 'Thời hạn', 'Số buổi', 'Thao tác'], state.plans.map((p) => `
    <tr><td><strong>${esc(p.name)}</strong></td><td>${money(p.price_vnd)}</td><td>${p.duration_months} tháng</td><td>${p.session_limit || 'Không giới hạn'}</td>
    <td><div class="actions"><button class="secondary small-btn" onclick="openPlanMembers(${p.id})">Hội viên</button><button class="secondary small-btn" onclick="editPlan(${p.id})">Sửa</button><button class="danger small-btn" onclick="deletePlan(${p.id})">Xóa</button></div></td></tr>`));
}

function renderPromotions() {
  table($('#promotionsTable'), ['Chương trình', 'Thời gian', 'Áp dụng', 'Ưu đãi', 'Đối tượng', 'Trạng thái', 'Thao tác'], state.promotions.map((p) => `
    <tr><td><strong>${esc(p.name)}</strong></td><td>${esc(p.start_date)} → ${esc(p.end_date)}</td><td>${esc(p.plan_name || 'Tất cả gói')}</td><td>${esc(promotionBenefit(p))}</td><td>${promotionAudienceLabel(p)}</td><td>${promotionBadge(p.status)}</td>
    <td><div class="actions">${p.status === 'active' ? `<button class="primary small-btn" onclick="newSubscription('', '', ${p.id})">Đăng ký</button>` : ''}<button class="secondary small-btn" onclick="openPromotionUsage(${p.id})">Lượt dùng</button><button class="secondary small-btn" onclick="editPromotion(${p.id})">Sửa</button><button class="danger small-btn" onclick="deletePromotion(${p.id})">Xóa</button></div></td></tr>`));
}

function renderSubscriptions() {
  table($('#subscriptionsTable'), ['Hội viên', 'Gói', 'Thời gian', 'Buổi', 'Khuyến mại', 'Trạng thái', 'Thao tác'], state.subscriptions.map((s) => `
    <tr><td>${memberCell(s.member_name, s.member_code, s.member_avatar)}</td><td>${esc(s.plan_name)}</td><td>${esc(s.start_date)} → ${esc(s.end_date)}</td><td>${s.sessions_total ? `${s.sessions_used}/${s.sessions_total}` : 'Không giới hạn'}</td><td>${esc(s.promotion_name || '')}${s.bonus_days_applied ? `<br><small>+${s.bonus_days_applied} ngày KM</small>` : ''}</td><td>${badge(s.status)}</td>
    <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${s.member_id})">Hồ sơ</button><button class="secondary small-btn" onclick="quickPaySubscription(${s.id})">Thu tiền</button><button class="secondary small-btn" onclick="quickCheckinMember(${s.member_id})">Check-in/out</button><button class="secondary small-btn" onclick="renewSubscription(${s.id})">Gia hạn</button><button class="secondary small-btn" onclick="changeSubscription(${s.id})">Đổi gói</button>${s.status === 'active' ? (s.frozen_until && s.frozen_until >= new Date().toISOString().slice(0, 10) ? `<button class="secondary small-btn" onclick="resumeSubscription(${s.id})">Mở bảo lưu</button>` : `<button class="secondary small-btn" onclick="freezeSubscription(${s.id})">Bảo lưu</button>`) + `<button class="secondary small-btn" onclick="transferSubscription(${s.id})">Chuyển nhượng</button><button class="danger small-btn" onclick="cancelSubscription(${s.id})">Hủy gói</button>` : ''}</div></td></tr>`));
}

function renderPayments() {
  table($('#invoicesTable'), ['Hội viên', 'Gói', 'Tổng', 'Giảm', 'Đã thu', 'Công nợ', 'Trạng thái', 'Thao tác'], state.invoices.map((i) => `
    <tr><td>${memberCellButton(i.member_name, i.member_code, i.member_avatar, '', i.member_id)}</td><td>${esc(i.plan_name || '')}${i.promotion_name ? `<br><small>${esc(i.promotion_name)}</small>` : ''}</td><td>${money(i.total_vnd)}</td><td>${money(i.discount_vnd)}</td><td>${money(i.paid_vnd)}</td><td>${money(i.debt_vnd)}${i.due_date ? `<br><small>Hạn thu ${esc(i.due_date)}</small>` : ''}</td><td>${badge(i.status)}${i.overdue ? ' <span class="badge expired">Quá hạn</span>' : ''}</td><td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${i.member_id})">Hồ sơ</button><button class="secondary small-btn" onclick="printReceipt(${i.id})">In biên nhận</button>${i.debt_vnd > 0 ? `<button class="primary small-btn" onclick="newPayment(${i.id})">Thu tiền</button>` : ''}</div></td></tr>`));
  table($('#paymentsTable'), ['Hội viên', 'Số tiền', 'Phương thức', 'Thời gian', 'Thao tác'], state.payments.map((p) => `
    <tr><td>${memberCellButton(p.member_name, p.member_code, p.member_avatar, '', p.member_id)}</td><td>${money(p.amount_vnd)}</td><td>${p.method === 'cash' ? 'Tiền mặt' : 'Chuyển khoản'}</td><td>${esc(p.paid_at)}</td><td><button class="secondary small-btn" onclick="openMemberDetail(${p.member_id})">Hồ sơ</button></td></tr>`));
}

function renderCheckins() {
  const todayText = localDateText(new Date());
  const checkins = state.checkins.filter((c) => {
    if (state.checkinFilter === 'today') return String(c.checkin_at).slice(0, 10) === todayText;
    if (state.checkinFilter === 'inside') return !c.checkout_at;
    if (state.checkinFilter === 'face') return c.source === 'face';
    if (state.checkinFilter === 'manual') return c.source !== 'face';
    return true;
  });
  table($('#checkinsTable'), ['Hội viên', 'Gói', 'Vào', 'Ra', 'Nguồn', 'Thao tác'], checkins.map((c) => `
    <tr><td>${memberCellButton(c.member_name, c.member_code, c.member_avatar, 'Ấn để xem ngày đi tập', c.member_id)}</td><td>${esc(c.plan_name || '')}</td><td>${esc(c.checkin_at)}</td><td>${esc(c.checkout_at || 'Đang trong phòng')}</td><td>${c.source === 'face' ? 'Quét mặt' : 'Thủ công'}</td>
    <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${c.member_id})">Hồ sơ</button>${c.checkout_at ? '' : `<button class="primary small-btn" onclick="checkout(${c.id})">Check-out</button>`}</div></td></tr>`));
}

function initials(name) {
  return String(name || '?').trim().split(/\s+/).slice(-2).map((part) => part[0]).join('').toUpperCase();
}

function faceEventImage(event) {
  try {
    const raw = JSON.parse(event.raw_payload || '{}');
    return raw.attenImage || raw.image || raw.image_url || raw.photo || raw.photo_url || raw.face_image || '';
  } catch { return ''; }
}
function showScanToast(event) {
  const el = $('#scanToast');
  if (!el) return;
  const member = state.members.find((m) => m.id === event.member_id || m.code === event.member_code);
  const accepted = event.result !== 'rejected';
  const title = event.result === 'checkout' ? 'Đã check-out' : event.result === 'duplicate' ? 'Vừa điểm danh xong' : accepted ? 'Hội viên vừa đến' : 'Không nhận diện được';
  const sub = member?.active_subscription;
  const scanImage = faceEventImage(event);
  const avatar = member?.avatar_path ? `<img src="${esc(member.avatar_path)}" alt="" />` : scanImage ? `<img src="${esc(scanImage)}" alt="" />` : esc(initials(member?.full_name || event.member_name || '?'));
  el.className = `scan-toast ${accepted ? 'accepted' : 'rejected'}`;
  const action = member
    ? `<button class="secondary small-btn" onclick="openMemberDetail(${member.id})">Hồ sơ</button>${!accepted ? `<button class="primary small-btn" onclick="newSubscription(${member.id})">Đăng ký/gia hạn</button>` : ''}`
    : `<button class="primary small-btn" onclick="newMemberFromFace(${event.id})">Thêm hội viên</button><button class="secondary small-btn" onclick="showPage('checkins')">Gắn hội viên</button>`;
  el.innerHTML = `<div class="scan-avatar">${avatar}</div><div><strong>${esc(title)}</strong><span>${esc(member?.full_name || event.member_name || 'Người lạ')}${member?.code || event.member_code ? ` · ${esc(member?.code || event.member_code)}` : ''}</span><small>${sub ? `${esc(sub.plan_name)} · đến ${esc(sub.end_date)}${member?.debt_vnd > 0 ? ` · Còn nợ ${money(member.debt_vnd)}` : ''}` : accepted ? 'Đã ghi nhận điểm danh' : esc(event.reason || 'Kiểm tra lại đăng ký mặt/gói tập')}</small><div class="actions">${action}</div></div>`;
  clearTimeout(state.scanToastTimer);
  state.scanToastTimer = setTimeout(() => el.classList.add('hidden'), 8000);
}

async function pollFaceEvents() {
  if (!state.token) return;
  const events = await api('/api/face-events');
  const latest = events[0];
  if (!latest) return;
  if (state.lastFaceEventId === null) {
    state.lastFaceEventId = latest.id;
    return;
  }
  if (latest.id > state.lastFaceEventId) {
    state.lastFaceEventId = latest.id;
    if (state.pendingFaceMemberId && !latest.member_id && latest.external_member_id) {
      await api(`/api/members/${state.pendingFaceMemberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: latest.external_member_id }) }).catch(() => null);
      toast('Đã nhận mặt và tự gắn mã máy quét cho hội viên');
      state.pendingFaceMemberId = null;
      closeModal();
    }
    await loadAll();
    showScanToast(latest);
    if (state.pendingFaceMemberId && latest.member_id === state.pendingFaceMemberId && latest.result !== 'rejected') {
      toast('Đã nhận mặt hội viên, từ giờ quét là app tự điểm danh');
      state.pendingFaceMemberId = null;
      closeModal();
    }
  }
}

function renderKiosk() {
  const info = $('#deviceInfo');
  if (info) {
    const url = state.deviceInfo?.webhook_urls?.[0] || '';
    info.textContent = url ? `Máy quét cùng LAN gửi về: ${url}` : '';
  }
  const form = $('#dahahiForm');
  const settings = state.dahahiSettings;
  if (form && settings) {
    form.elements.domain.value = settings.domain || '';
    form.elements.api_url.value = settings.api_url || '';
    form.elements.app_key.value = settings.app_key || '';
    form.elements.secret_key.value = '';
    form.elements.secret_key.placeholder = settings.secret_set ? 'Đã lưu Secret Key, để trống nếu không đổi' : 'Nhập API Secret Key';
    form.elements.device_code.value = settings.device_code || '';
    form.elements.poll_minutes.value = settings.poll_minutes || 10;
    form.elements.enabled.checked = Boolean(settings.enabled);
    $('#dahahiStatus').textContent = settings.last_status || (settings.last_sync_at ? `Đồng bộ gần nhất: ${settings.last_sync_at}` : 'Chưa đồng bộ DAHAHI.');
  }
  const simulateEl = $('#simulateMember');
  if (simulateEl) simulateEl.innerHTML = state.members.length ? memberOptions() : '<option value="">Chưa có hội viên, quét như khách mới</option>';
  const unknownEl = $('#unknownFaces');
  if (unknownEl) {
    const unknown = state.faceEvents.filter((event) => event.result === 'rejected' && !event.member_id && event.external_member_id);
    unknownEl.innerHTML = unknown.length ? unknown.map((event) => `
      <div class="list-item unknown-face-item">
        <div><strong>Mã mặt: ${esc(event.external_member_id)}</strong><br><small>${esc(event.occurred_at)}</small></div>
        <select id="unknownMember-${event.id}">${state.members.length ? memberOptions() : '<option value="">Chưa có hội viên</option>'}</select>
        <div class="actions">
          <button class="primary small-btn" onclick="newMemberFromFace(${event.id})">Thêm hội viên</button>
          <button class="secondary small-btn" onclick="assignFaceCode(${event.id}, '${esc(event.external_member_id)}')">Gắn hội viên</button>
          <button class="danger small-btn" onclick="deleteFaceEvent(${event.id})">Xóa</button>
        </div>
      </div>`).join('') : '<p>Không có mặt mới cần gắn.</p>';
  }
}

async function deleteFaceEvent(eventId) {
  if (!confirm('Xóa lượt quét test này?')) return;
  await api(`/api/face-events/${eventId}`, { method: 'DELETE' });
  await loadAll();
  toast('Đã xóa lượt quét');
}

async function assignFaceCode(eventId, externalId) {
  const memberId = Number($(`#unknownMember-${eventId}`)?.value || 0);
  if (!memberId) return;
  await api(`/api/members/${memberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
  await loadAll();
  toast('Đã gắn mặt, từ giờ quét là app tự nhận');
}

function renderPt() {
  table($('#trainersTable'), ['PT', 'Chuyên môn', 'Hoa hồng', 'Buổi', 'Hoa hồng đã tính', 'Thao tác'], state.trainers.map((t) => `
    <tr><td><strong>${esc(t.full_name)}</strong><br><small>${esc(t.phone || '')}</small></td><td>${esc(t.specialty || '')}</td><td>${t.commission_percent}%</td><td>${t.sessions_total}</td><td>${money(t.commission_total_vnd)}</td>
    <td><button class="danger small-btn" onclick="deleteTrainer(${t.id})">Xóa</button></td></tr>`));
  table($('#ptSessionsTable'), ['Thời gian', 'PT', 'Hội viên', 'Giá buổi', 'Trạng thái', 'Thao tác'], state.ptSessions.map((p) => `
    <tr><td>${esc(p.scheduled_at)}</td><td>${esc(p.trainer_name)}</td><td>${memberCell(p.member_name, p.member_code, p.member_avatar)}</td><td>${money(p.price_vnd)}</td><td>${badge(p.status)}</td>
    <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${p.member_id})">Hồ sơ</button>${p.status === 'scheduled' ? `<button class="primary small-btn" onclick="updatePtSession(${p.id}, 'completed')">Đã dạy</button><button class="secondary small-btn" onclick="updatePtSession(${p.id}, 'no_show')">Vắng</button><button class="danger small-btn" onclick="updatePtSession(${p.id}, 'cancelled')">Hủy</button>` : ''}</div></td></tr>`));
}

function renderClasses() {
  table($('#classesTable'), ['Lớp', 'Thời gian', 'PT', 'Chỗ', 'Chờ', 'Thao tác'], state.classes.map((c) => `
    <tr><td><strong>${esc(c.title)}</strong><br><small>${esc(c.note || '')}</small></td><td>${esc(c.starts_at)}</td><td>${esc(c.trainer_name || '')}</td><td>${c.booked_count}/${c.capacity}</td><td>${c.waitlist_count}</td>
    <td><div class="actions"><button class="primary small-btn" onclick="bookClassPrompt(${c.id})">Đặt chỗ</button><button class="secondary small-btn" onclick="viewClassBookings(${c.id})">Danh sách</button></div></td></tr>`));
}

function renderPos() {
  table($('#productsTable'), ['Sản phẩm', 'Giá', 'Tồn kho', 'Thao tác'], state.products.map((p) => `
    <tr><td><strong>${esc(p.name)}</strong></td><td>${money(p.price_vnd)}</td><td>${p.stock}${p.stock <= 5 ? ' <span class="badge expired">Sắp hết</span>' : ''}</td>
    <td><div class="actions"><button class="primary small-btn" onclick="newSale(${p.id})">Bán</button><button class="secondary small-btn" onclick="editProduct(${p.id})">Sửa</button><button class="danger small-btn" onclick="deleteProduct(${p.id})">Xóa</button></div></td></tr>`));
  table($('#salesTable'), ['Thời gian', 'Sản phẩm', 'Hội viên', 'SL', 'Tổng', 'Phương thức'], state.sales.map((s) => `
    <tr><td>${esc(s.created_at)}</td><td>${esc(s.product_name)}</td><td>${s.member_name ? memberCellButton(s.member_name, s.member_code, s.member_avatar, '', s.member_id) : 'Khách lẻ'}</td><td>${s.quantity}</td><td>${money(s.total_vnd)}</td><td>${s.method === 'cash' ? 'Tiền mặt' : 'Chuyển khoản'}</td></tr>`));
}

function renderReports() {
  const report = state.report;
  if (!report) return;
  const form = $('#reportForm');
  if (form && !form.elements.from.value) form.elements.from.value = report.from;
  if (form && !form.elements.to.value) form.elements.to.value = report.to;
  const stats = [
    ['Doanh thu', money(report.revenue_vnd), "showPage('payments')"],
    ['Doanh thu bán hàng', money(report.pos_revenue_vnd || 0), "showPage('payments')"],
    ['Hoàn tiền', money(report.refunds_vnd), "showPage('payments')"],
    ['Chi phí', money(report.expenses_vnd), ""],
    ['Lợi nhuận', money(report.profit_vnd), ""],
    ['Hội viên mới', report.new_members, "showPage('members')"],
    ['Lượt check-in', report.checkins, "showPage('checkins')"],
    ['Đang trong phòng', report.inside_now, "showPage('checkins')"],
  ];
  $('#reportStats').innerHTML = stats.map(([label, value, action]) => `<article class="stat ${action ? 'clickable' : ''}" ${action ? `onclick="${action}"` : ''}><span>${label}</span><strong>${value}</strong></article>`).join('');
  $('#reportByPlan').innerHTML = report.by_plan.length ? report.by_plan.map((item) => `<div class="list-item"><strong>${esc(item.plan_name)}</strong><span>${item.invoices} hóa đơn · ${money(item.revenue_vnd)}</span></div>`).join('') : '<p>Chưa có doanh thu theo gói.</p>';
  const maxHour = Math.max(...report.peak_hours.map((item) => item.total), 1);
  $('#reportPeakHours').innerHTML = report.peak_hours.length ? report.peak_hours.map((item) => `<div class="list-item"><span>${String(item.hour).padStart(2, '0')}:00</span><span class="peak-bar" style="width:${Math.round(item.total / maxHour * 160)}px"></span><strong>${item.total}</strong></div>`).join('') : '<p>Chưa có dữ liệu giờ cao điểm.</p>';
  $('#reportAtRisk').innerHTML = report.at_risk.length ? report.at_risk.map((item) => `<div class="list-item">${memberCell(item.full_name, item.code, item.avatar_path, item.last_checkin ? `Lần cuối ${item.last_checkin}` : 'Chưa check-in')}<button class="secondary small-btn" onclick="openMemberDetail(${item.id})">Hồ sơ</button></div>`).join('') : '<p>Không có hội viên lâu chưa đến.</p>';
  table($('#expensesTable'), ['Ngày', 'Danh mục', 'Số tiền', 'Ghi chú', 'Thao tác'], report.expenses.map((e) => `
    <tr><td>${esc(e.spent_on)}</td><td>${esc(e.category)}</td><td>${money(e.amount_vnd)}</td><td>${esc(e.note || '')}</td><td><button class="danger small-btn" onclick="deleteExpense(${e.id})">Xóa</button></td></tr>`));
}

function renderUsers() {
  const roleText = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
  table($('#usersTable'), ['Tài khoản', 'Họ tên', 'Vai trò', 'Trạng thái', 'Thao tác'], state.users.map((u) => `
    <tr><td><strong>${esc(u.username)}</strong></td><td>${esc(u.full_name || '')}</td><td>${roleText[u.role] || u.role}</td><td>${u.is_active ? 'Đang dùng' : 'Đã khóa'}</td>
    <td><button class="secondary small-btn" onclick="editUser(${u.id})">Sửa</button></td></tr>`));
  $('#auditList').innerHTML = state.auditLogs.length ? state.auditLogs.map((item) => `<div class="list-item"><div><strong>${esc(item.action)}</strong><br><small>${esc(item.detail || '')}</small></div><span>${esc(item.username || '')}<br><small>${esc(item.created_at)}</small></span></div>`).join('') : '<p>Chưa có nhật ký.</p>';
}

function trainerOptions(selected = '') { return state.trainers.map((t) => `<option value="${t.id}" ${String(t.id) === String(selected) ? 'selected' : ''}>${esc(t.full_name)}</option>`).join(''); }
function newTrainer() {
  openModal('Thêm PT', `<label>Họ tên<input name="full_name" required /></label><label>Điện thoại<input name="phone" /></label><label>Chuyên môn<input name="specialty" /></label><label>Hoa hồng buổi dạy (%)<input name="commission_percent" type="number" min="0" max="100" value="0" /></label>`, (data) => api('/api/trainers', { method: 'POST', body: JSON.stringify({ ...data, commission_percent: Number(data.commission_percent || 0) }) }));
}
async function deleteTrainer(id) { if (!confirm('Xóa PT này?')) return; await api(`/api/trainers/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }
function newPtSession() {
  openModal('Thêm lịch PT', `<label>PT<select name="trainer_id">${trainerOptions()}</select></label><label>Hội viên<select name="member_id">${memberOptions()}</select></label><label>Thời gian<input name="scheduled_at" type="datetime-local" required /></label><label>Giá buổi<input name="price_vnd" type="text" inputmode="numeric" data-money value="0" /></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/pt-sessions', { method: 'POST', body: JSON.stringify({ trainer_id: Number(data.trainer_id), member_id: Number(data.member_id), scheduled_at: data.scheduled_at.replace('T', ' '), price_vnd: Number(data.price_vnd || 0), note: data.note }) }));
}
async function updatePtSession(id, status) { await api(`/api/pt-sessions/${id}`, { method: 'PUT', body: JSON.stringify({ status }) }); await loadAll(); toast('Đã cập nhật'); }

function newClass() {
  openModal('Thêm lớp học', `<label>Tên lớp<input name="title" placeholder="Yoga, Zumba, Kickboxing..." required /></label><label>Thời gian<input name="starts_at" type="datetime-local" required /></label><label>PT<select name="trainer_id"><option value="">Không có</option>${trainerOptions()}</select></label><label>Sức chứa<input name="capacity" type="number" min="1" value="20" /></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/classes', { method: 'POST', body: JSON.stringify({ title: data.title, starts_at: data.starts_at.replace('T', ' '), trainer_id: data.trainer_id ? Number(data.trainer_id) : null, capacity: Number(data.capacity || 20), note: data.note }) }));
}
function bookClassPrompt(sessionId) {
  openModal('Đặt chỗ lớp học', `<label>Hội viên<select name="member_id">${memberOptions()}</select></label><p class="device-info full">Lớp đầy thì hội viên vào danh sách chờ, có người hủy sẽ tự được lên chỗ.</p>`, async (data) => {
    const result = await api(`/api/classes/${sessionId}/book`, { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id) }) });
    setTimeout(() => toast(result.status === 'waitlist' ? 'Lớp đầy, đã vào danh sách chờ' : 'Đã đặt chỗ'), 350);
    return result;
  });
}
async function viewClassBookings(sessionId) {
  const session = await api(`/api/classes/${sessionId}`);
  const rows = session.bookings.map((b) => `<div class="list-item">${memberCell(b.member_name, b.member_code, b.member_avatar)}<div class="actions">${badge(b.status)}<button class="danger small-btn" onclick="cancelClassBooking(${b.id}, ${sessionId})">Hủy chỗ</button></div></div>`).join('') || '<p>Chưa có ai đặt chỗ.</p>';
  openModal(`Danh sách lớp ${session.title}`, `<div class="full">${rows}</div>`, async () => null);
}
async function cancelClassBooking(bookingId, sessionId) {
  const result = await api(`/api/class-bookings/${bookingId}/cancel`, { method: 'POST', body: '{}' });
  await loadAll();
  toast(result.promoted_member_id ? 'Đã hủy, hội viên chờ đã được lên chỗ' : 'Đã hủy chỗ');
  viewClassBookings(sessionId);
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
  link.download = 'qlgym-backup.db';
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
  openModal('Nhập chỉ số cơ thể', `<label>Ngày đo<input name="measured_on" type="date" /></label><label>Cân nặng (kg)<input name="weight_kg" type="number" step="0.1" min="0" /></label><label>Chiều cao (cm)<input name="height_cm" type="number" step="0.1" min="0" /></label><label>Mỡ cơ thể (%)<input name="body_fat_percent" type="number" step="0.1" min="0" /></label><label>Ghi chú<input name="note" /></label>`, async (data) => {
    const result = await api(`/api/members/${memberId}/measurements`, { method: 'POST', body: JSON.stringify(data) });
    setTimeout(() => openMemberDetail(memberId), 350);
    return result;
  });
}
function printReceipt(invoiceId) {
  const invoice = state.invoices.find((item) => item.id === invoiceId);
  if (!invoice) return;
  const win = window.open('', '_blank');
  win.document.write(`<html><head><title>Biên nhận</title><style>body{font-family:Arial,sans-serif;padding:24px}h2{margin:0 0 4px}.row{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #ddd}</style></head><body><h2>CLUB GYM BẮC CƯỜNG</h2><p>Biên nhận thanh toán</p><div class="row"><span>Hội viên</span><strong>${esc(invoice.member_name)} (${esc(invoice.member_code)})</strong></div><div class="row"><span>Gói tập</span><span>${esc(invoice.plan_name || '')}</span></div><div class="row"><span>Tổng</span><span>${money(invoice.total_vnd)}</span></div><div class="row"><span>Giảm giá</span><span>${money(invoice.discount_vnd)}</span></div><div class="row"><span>Đã thu</span><span>${money(invoice.paid_vnd)}</span></div><div class="row"><span>Còn nợ</span><strong>${money(invoice.debt_vnd)}</strong></div><p>Ngày in: ${new Date().toLocaleString('vi-VN')}</p><script>window.print()</` + `script></body></html>`);
  win.document.close();
}

function newExpense() {
  openModal('Thêm chi phí', `<label>Ngày chi<input name="spent_on" type="date" required /></label><label>Danh mục<input name="category" placeholder="Điện, nước, lương, sửa chữa..." required /></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money required /></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/expenses', { method: 'POST', body: JSON.stringify({ ...data, amount_vnd: Number(data.amount_vnd) }) }));
}
async function deleteExpense(id) { if (!confirm('Xóa chi phí này?')) return; await api(`/api/expenses/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }
async function exportCsv(kind) {
  const response = await fetch(`/api/reports/export?kind=${kind}`, { headers: { Authorization: `Bearer ${state.token}` } });
  if (!response.ok) { toast('Không xuất được dữ liệu', true); return; }
  const blob = await response.blob();
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `qlgym-${kind}.csv`;
  link.click();
  URL.revokeObjectURL(link.href);
}

function newUser() {
  openModal('Thêm tài khoản', `<label>Tên đăng nhập<input name="username" required /></label><label>Họ tên<input name="full_name" /></label><label>Mật khẩu<input name="password" type="password" required /></label><label>Vai trò<select name="role"><option value="staff">Nhân viên</option><option value="trainer">PT</option><option value="admin">Quản trị viên</option></select></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p>`, (data) => api('/api/users', { method: 'POST', body: JSON.stringify(data) }));
}
function editUser(id) {
  const u = state.users.find((item) => item.id === id);
  openModal('Sửa tài khoản', `<label>Họ tên<input name="full_name" value="${esc(u.full_name || '')}" /></label><label>Vai trò<select name="role"><option value="staff" ${u.role === 'staff' ? 'selected' : ''}>Nhân viên</option><option value="trainer" ${u.role === 'trainer' ? 'selected' : ''}>PT</option><option value="admin" ${u.role === 'admin' ? 'selected' : ''}>Quản trị viên</option></select></label><label>Mật khẩu mới (để trống nếu không đổi)<input name="password" type="password" /></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p><label class="checkbox full"><input name="is_active" type="checkbox" ${u.is_active ? 'checked' : ''} /> Đang dùng</label>`, (data) => api(`/api/users/${id}`, { method: 'PUT', body: JSON.stringify({ ...data, is_active: data.is_active === 'on' }) }));
}

function freezeSubscription(id) {
  openModal('Bảo lưu gói', `<label>Số ngày bảo lưu<input name="days" type="number" min="1" required /></label><label>Lý do<input name="reason" placeholder="Đi công tác, chấn thương..." /></label><p class="device-info full">Trong thời gian bảo lưu hội viên không check-in được; ngày hết hạn tự cộng thêm số ngày bảo lưu.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${id}/freeze`, { method: 'POST', body: JSON.stringify({ days: Number(data.days), reason: data.reason }) });
    setTimeout(() => openMemberDetail(result.member_id), 350);
    return result;
  });
}
async function resumeSubscription(id) { const result = await api(`/api/subscriptions/${id}/resume`, { method: 'POST', body: '{}' }); await loadAll(); toast('Đã mở bảo lưu'); openMemberDetail(result.member_id); }
function cancelSubscription(id) {
  openModal('Hủy gói & hoàn tiền', `<label>Lý do hủy<input name="reason" /></label><p class="device-info full">App tự tính phần đã dùng theo ngày/buổi; phần tiền đã trả vượt phần đã dùng sẽ ghi hoàn tiền và hủy hóa đơn.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${id}/cancel`, { method: 'POST', body: JSON.stringify({ reason: data.reason }) });
    setTimeout(() => { toast(`Đã hủy gói, hoàn ${money(result.refund_vnd || 0)}`); openMemberDetail(result.member_id); }, 350);
    return result;
  });
}
function transferSubscription(id) {
  openModal('Chuyển nhượng gói', `<label>Hội viên nhận<select name="to_member_id">${memberOptions()}</select></label><p class="device-info full">Gói và hóa đơn chuyển sang hội viên nhận, giữ nguyên ngày hết hạn và số buổi còn lại.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${id}/transfer`, { method: 'POST', body: JSON.stringify({ to_member_id: Number(data.to_member_id) }) });
    setTimeout(() => openMemberDetail(result.member_id), 350);
    return result;
  });
}

function renderAll() {
  renderBell();
  const closeBtn = document.querySelector('#closeShopBtn'); if (closeBtn) closeBtn.classList.toggle('hidden', state.user?.role === 'trainer'); renderMembers(); renderPlans(); renderPromotions(); renderSubscriptions(); renderPayments(); renderCheckins(); renderKiosk();  renderPos(); renderReports(); renderUsers();
  if (state.page === 'dashboard') renderDashboard().catch((e) => toast(e.message, true));
}

function showPage(page) {
  state.page = page;
  document.querySelectorAll('.nav').forEach((btn) => btn.classList.toggle('active', btn.dataset.page === page));
  document.querySelectorAll('.page').forEach((el) => el.classList.add('hidden'));
  $(`#${page}Page`).classList.remove('hidden');
  $('#pageTitle').textContent = pageMeta[page][0];
  $('#pageSubtitle').textContent = pageMeta[page][1];
  if (page === 'dashboard') renderDashboard().catch((e) => toast(e.message, true));
}

function openModal(title, fieldsHtml, onSubmit) {
  $('#modalTitle').textContent = title;
  const form = $('#modalForm');
  form.innerHTML = `<div class="form-grid">${fieldsHtml}</div><button class="primary" type="submit">Lưu</button>`;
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
    const avatarFile = form.elements.avatar_file?.files?.[0];
    delete data.avatar_file;
    if (avatarFile) {
      data.avatar_path = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(avatarFile);
      });
    }
    try { await onSubmit(data); closeModal(); await loadAll(); toast('Đã lưu'); }
    catch (error) { toast(error.message, true); }
    finally { saving = false; if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu'; } }
  };
}

let enrollStream = null;
let enrollTimer = null;
function stopEnrollCamera() {
  enrollStream?.getTracks().forEach((track) => track.stop());
  enrollStream = null;
  if (enrollTimer) { clearInterval(enrollTimer); enrollTimer = null; }
}
function closeModal() { if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; } stopEnrollCamera(); document.querySelector('.modal-card')?.classList.remove('wide'); $('#modal').classList.add('hidden'); }
function memberOptions(selected = '') { return state.members.map((m) => `<option value="${m.id}" ${String(m.id) === String(selected) ? 'selected' : ''}>${esc(m.full_name)} (${esc(m.code)})</option>`).join(''); }
function planOptions(selected = '') { return state.plans.filter((p) => p.is_active).map((p) => `<option value="${p.id}" ${String(p.id) === String(selected) ? 'selected' : ''}>${esc(p.name)} - ${money(p.price_vnd)}</option>`).join(''); }
function invoiceOptions(selected = '') { return state.invoices.filter((i) => i.debt_vnd > 0).map((i) => `<option value="${i.id}" ${String(i.id) === String(selected) ? 'selected' : ''}>${esc(i.member_name)} - còn nợ ${money(i.debt_vnd)}</option>`).join(''); }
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
    <label>Họ tên<input name="full_name" value="${esc(member.full_name || '')}" required /></label>
    <label>Số điện thoại<input name="phone" value="${esc(member.phone || '')}" required /></label>
    <label>Ngày sinh<input name="birth_date" type="date" value="${esc(member.birth_date || '')}" /></label>
    <div class="avatar-field full">
      ${avatarHtml(member.full_name || '?', member.avatar_path, 'member-avatar large')}
      <label>Ảnh mặt hội viên<small>${member.avatar_path ? 'Ảnh đã nhận từ máy quét. Chỉ cần hỏi tên và số điện thoại rồi lưu.' : 'Bảo khách đưa mặt vào máy quét trước, ảnh sẽ tự nhảy vào đây. Chưa quét thì lưu xong app sẽ chờ quét.'}</small></label>
      <input name="avatar_path" type="hidden" value="${esc(member.avatar_path || '')}" />
    </div>
    <details class="full more-fields"><summary>Thông tin thêm</summary><div class="form-grid">
      <label>Email<input name="email" value="${esc(member.email || '')}" /></label>
      <label>Giới tính<input name="gender" value="${esc(member.gender || '')}" placeholder="Nam/Nữ" /></label>
      <label class="full">Địa chỉ<input name="address" value="${esc(member.address || '')}" /></label>
      <label class="full">Ghi chú<textarea name="note">${esc(member.note || '')}</textarea></label>
    </div></details>
    ${member.id ? '' : `<label>Gói tập<select name="plan_id" onchange="togglePaidAmount(this)"><option value="">Chưa chọn gói</option>${planOptions()}</select></label><label id="paidAmountField" style="display:none">Thu tiền ngay<input name="paid_amount" data-money inputmode="numeric" placeholder="0" /></label><label>Cho tập thử (số ngày, 0 = không)<input name="trial_days" type="number" min="0" max="30" value="0" /></label>`}
    <label class="checkbox full"><input name="is_locked" type="checkbox" ${member.is_locked ? 'checked' : ''} /> Tạm khóa hội viên</label>`;
}
function togglePaidAmount(select) { const field = select.closest('form')?.querySelector('#paidAmountField'); if (field) field.style.display = select.value ? '' : 'none'; }
function previewAvatar(input) {
  const file = input.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const avatar = input.closest('.avatar-field')?.querySelector('.member-avatar');
    if (avatar) avatar.innerHTML = `<img src="${reader.result}" alt="" />`;
  };
  reader.readAsDataURL(file);
}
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
    </div>`, async () => {});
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
    // Thu ngay tối đa bằng công nợ còn lại: gói được giảm giá (khuyến mại) thì
    // số nhập tay có thể vượt công nợ, thu vượt sẽ lỗi trong khi hội viên và
    // gói đã tạo xong — chỉ thu đúng phần còn nợ.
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
    const member = await createMemberWithPlan(data);
    if (event?.external_member_id) {
      await api(`/api/members/${member.id}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: event.external_member_id }) });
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
  // Mặt phải nằm chính giữa: vùng giữa khung phải nét và sáng hơn hẳn vùng ngoài.
  let cBright = 0, cEdge = 0, cCount = 0, oEdge = 0, oCount = 0;
  for (let y = 0; y < 120; y += 2) {
    for (let x = 0; x < 160; x += 2) {
      const i = (y * 160 + x) * 4;
      const gray = (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
      const inCenter = x >= 48 && x < 112 && y >= 24 && y < 96;
      if (x + 2 < 160) {
        const j = (y * 160 + x + 2) * 4;
        const diff = Math.abs(gray - (pixels[j] + pixels[j + 1] + pixels[j + 2]) / 3);
        if (inCenter) { cEdge += diff; } else { oEdge += diff; oCount += 1; }
      }
      if (inCenter) { cBright += gray; cCount += 1; }
    }
  }
  const centerSharp = cEdge / Math.max(cCount, 1);
  const outerSharp = oEdge / Math.max(oCount, 1);
  const centerBright = cBright / Math.max(cCount, 1);
  if (centerBright < 55 || centerBright > 225) return { ok: false, message: 'Đưa mặt vào giữa khung, tránh tối hoặc chói ở giữa' };
  if (centerSharp < 6) return { ok: false, message: 'Đưa mặt vào chính giữa khung và giữ yên cho nét' };
  if (centerSharp < outerSharp) return { ok: false, message: 'Mặt chưa ở giữa khung, chỉnh lại cho mặt vào vòng tròn giữa' };
  return { ok: true, message: 'Mặt đã nét, đang chụp…' };
}
async function showCameraEnroll() {
  openModal('Quét mặt hội viên mới', `
    <div class="full">
      <div class="face-frame"><video id="enrollVideo" autoplay playsinline muted style="width:100%;border-radius:16px;background:#0f172a"></video><div class="face-guide"></div></div>
      <p id="enrollStatus">Đang mở camera… Đưa mặt vào giữa khung, đủ sáng và giữ yên để ảnh nét, sau này máy mới nhận diện đúng.</p>
      <div class="actions"><button class="secondary" type="button" onclick="skipCameraEnroll()">Nhập tay không quét</button></div>
    </div>`, async () => {});
  const video = $('#enrollVideo');
  const status = $('#enrollStatus');
  const saveBtn = document.querySelector('#modalForm button[type="submit"]');
  if (saveBtn) saveBtn.style.display = 'none';
  try {
    enrollStream = await navigator.mediaDevices.getUserMedia({ video: true });
    video.srcObject = enrollStream;
    enrollStream.getTracks().forEach((track) => track.addEventListener('ended', () => {
      if (enrollTimer) { clearInterval(enrollTimer); enrollTimer = null; }
      status.textContent = 'Camera đã tắt, bật lại camera rồi bấm Thêm hội viên để quét lại.';
    }));
  } catch {
    status.textContent = 'Không mở được camera. Bấm Nhập tay không quét, hoặc bảo khách đưa mặt vào máy DAH-1017.';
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
    <label>Thời hạn (tháng)<input name="duration_months" type="number" min="1" step="1" value="${plan.duration_months || 1}" placeholder="Ví dụ: 2, 5, 9, 18" required /></label>
    <label>Giá (VNĐ)<input name="price_vnd" type="text" inputmode="numeric" data-money value="${esc(plan.price_vnd || '')}" required /></label>
    <label>Số buổi (để trống = không giới hạn)<input name="session_limit" type="number" min="1" value="${esc(plan.session_limit || '')}" /></label>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${plan.is_active === 0 ? '' : 'checked'} /> Đang bán gói này</label>`;
}
function normalizePlan(data) { data.price_vnd = Number(data.price_vnd); data.duration_months = Number(data.duration_months); data.name = `${data.duration_months} tháng`; data.description = ''; data.session_limit = data.session_limit === '' ? null : Number(data.session_limit); return data; }
function newPlan() { openModal('Thêm gói tập', planForm(), (data) => api('/api/plans', { method: 'POST', body: JSON.stringify(normalizePlan(data)) })); }
function editPlan(id) { const p = state.plans.find((x) => x.id === id); openModal('Sửa gói tập', planForm(p), (data) => api(`/api/plans/${id}`, { method: 'PUT', body: JSON.stringify(normalizePlan(data)) })); }
async function deletePlan(id) { if (!confirm('Xóa gói tập này?')) return; await api(`/api/plans/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function promotionForm(promotion = {}) {
  return `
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
    <label>Áp dụng cho<select name="applies_to">
      <option value="all" ${promotion.applies_to === 'all' ? 'selected' : ''}>Mọi đăng ký</option>
      <option value="new_member" ${promotion.applies_to === 'new_member' ? 'selected' : ''}>Chỉ thành viên mới đăng ký lần đầu</option>
      <option value="renewal" ${promotion.applies_to === 'renewal' ? 'selected' : ''}>Chỉ thành viên gia hạn</option>
    </select></label>
    <p class="device-info full">Khuyến mại tính theo ngày đăng ký: đăng ký trong thời gian khuyến mại thì được hưởng, kể cả ngày bắt đầu tập nằm sau đợt khuyến mại.</p>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${promotion.is_active === 0 ? '' : 'checked'} /> Bật chương trình</label>`;
}
function togglePromotionFields(select) {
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
  // Cộng tháng rồi trừ 1 ngày, giống hệt cách tính của máy chủ: ngày 31/01
  // gói 1 tháng hết 28/02 (không tràn sang 03/03 như Date mặc định).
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
  openModal('Đăng ký gói', `<label>Hội viên<select name="member_id" onchange="updateSubscriptionPreview(true)">${memberOptions(memberId)}</select></label><label>Gói tập<select name="plan_id" onchange="updateSubscriptionPreview(true)">${planOptions(planId)}</select></label><label>Ngày bắt đầu<input name="start_date" type="date" value="${localDateText(new Date())}" onchange="updateSubscriptionPreview()" /></label><label>Khuyến mại (tự chọn ưu đãi tốt nhất theo ngày đăng ký hôm nay)<select name="promotion_id" onchange="updateSubscriptionPreview()">${promotionOptions(promotionId, memberId, planId)}</select></label><p id="subscriptionPreview" class="device-info full"></p>`, async (data) => {
    const created = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), plan_id: Number(data.plan_id), start_date: data.start_date, promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) });
    setTimeout(() => openMemberDetail(created.member_id), 350);
    return created;
  });
  updateSubscriptionPreview(true);
}
function renewSubscription(id) { const s = state.subscriptions.find((x) => x.id === id); openModal('Gia hạn gói', `<label>Gói gia hạn<select name="plan_id">${planOptions(s.plan_id)}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions('', s.member_id, s.plan_id)}</select></label>`, async (data) => { const created = await api(`/api/subscriptions/${id}/renew`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }); setTimeout(() => openMemberDetail(created.member_id || s.member_id), 350); return created; }); }
function changeSubscription(id) { const s = state.subscriptions.find((x) => x.id === id); openModal('Đổi gói', `<label>Gói mới<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions('', ${s?.member_id || 0}, this.value)">${planOptions()}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions('', s?.member_id, s?.plan_id)}</select></label><p class="device-info full">Giá trị phần chưa dùng của gói cũ sẽ được trừ vào hóa đơn gói mới.</p>`, async (data) => { const created = await api(`/api/subscriptions/${id}/change`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }); setTimeout(() => openMemberDetail(created.member_id || s?.member_id), 350); return created; }); }

function newPayment(invoiceId = '') {
  const invoice = state.invoices.find((item) => item.id === Number(invoiceId));
  openModal('Thu tiền', `<label>Hóa đơn<select name="invoice_id">${invoiceOptions(invoiceId)}</select></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money value="${esc(invoice?.debt_vnd || '')}" required /></label><label>Phương thức<select name="method" onchange="toggleVietqr(this)"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản (quét QR)</option></select></label><p class="device-info full">Có thể thu một phần, phần còn nợ vẫn hiện lại ở bảng công nợ.</p><div id="vietqrBox"></div><label>Ghi chú<input name="note" /></label>`, async (data) => {
    const payment = await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: Number(data.invoice_id), amount_vnd: Number(data.amount_vnd), method: data.method, note: data.note }) });
    const paidInvoice = state.invoices.find((item) => item.id === Number(data.invoice_id));
    if (paidInvoice) setTimeout(() => openMemberDetail(paidInvoice.member_id), 350);
    return payment;
  });
}
async function toggleVietqr(select) {
  const box = $('#vietqrBox');
  if (!box) return;
  // Đổi phương thức hoặc tạo QR mới đều dừng lần hỏi SePay cũ trước đã.
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (select.value !== 'transfer') { box.innerHTML = ''; return; }
  const form = select.closest('form');
  const invoiceId = Number(form?.invoice_id?.value || 0);
  const amount = Number(String(form?.amount_vnd?.value || '0').replace(/\D/g, '')) || 0;
  if (!invoiceId || !amount) { box.innerHTML = '<p>Chọn hóa đơn và nhập số tiền để hiện mã QR.</p>'; return; }
  box.innerHTML = '<p>Đang tạo mã QR…</p>';
  try {
    const qr = await api(`/api/vietqr?invoice_id=${invoiceId}&amount=${amount}`);
    if (!qr.url) { box.innerHTML = '<p>Chưa nhập tài khoản VietQR. Vào trang Thanh toán để nhập ngân hàng và số tài khoản.</p>'; return; }
    box.innerHTML = `<div style="text-align:center"><img src="${qr.url}" alt="Mã QR chuyển khoản" style="width:220px;border-radius:16px"><p>Khách quét mã này, nội dung <strong>${esc(qr.code)}</strong>. Đang chờ tiền về…</p><p id="vietqrStatus"></p></div>`;
    vietqrTimer = setInterval(async () => {
      try {
        const status = await api(`/api/vietqr/status?invoice_id=${invoiceId}`);
        if (status.paid) {
          clearInterval(vietqrTimer);
          vietqrTimer = null;
          $('#vietqrStatus').textContent = `Đã nhận ${status.amount.toLocaleString('vi-VN')}đ — thanh toán thành công!`;
          toast('Đã nhận tiền, hóa đơn đã thanh toán');
          await loadAll();
          closeModal();
        }
      } catch { /* chưa có tiền thì chờ tiếp */ }
    }, 5000);
  } catch { box.innerHTML = '<p>Không tạo được mã QR, thử lại sau.</p>'; }
}
async function saveVietqr() {
  const payload = { bank: $('#vietqrBank').value.trim(), account: $('#vietqrAccount').value.trim(), account_name: $('#vietqrName').value.trim(), sepay_token: $('#vietqrSepay').value.trim() };
  state.vietqr = await api('/api/settings/vietqr', { method: 'PUT', body: JSON.stringify(payload) });
  toast('Đã lưu thông tin VietQR');
}
function fillVietqrForm() {
  const v = state.vietqr || {};
  if ($('#vietqrBank')) $('#vietqrBank').value = v.bank || '';
  if ($('#vietqrAccount')) $('#vietqrAccount').value = v.account || '';
  if ($('#vietqrName')) $('#vietqrName').value = v.account_name || '';
}
function renderBell() {
  const items = state.notifications || [];
  const badge = $('#bellBadge');
  if (badge) { badge.textContent = items.length; badge.classList.toggle('hidden', items.length === 0); }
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
  openModal('Check-in', `<label>Hội viên<select name="member_id">${memberOptions(memberId)}</select></label><label>Nguồn<select name="source"><option value="manual">Thủ công</option><option value="face">Quét mặt</option></select></label><p class="device-info full">Máy quét tự ghi lượt quét, không cần bấm ở đây. Chọn Thủ công khi tự bấm check-in cho khách; chỉ chọn Quét mặt khi ghi lại một lượt quét từ máy.</p>`, async (data) => {
    const checkin = await api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), source: data.source }) });
    setTimeout(() => openMemberDetail(checkin.member_id), 350);
    return checkin;
  });
}
async function checkout(id) { await api(`/api/checkins/${id}/checkout`, { method: 'POST', body: '{}' }); await loadAll(); toast('Đã check-out'); }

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
  if (member && !member.active_subscription) { toast('Hội viên chưa có gói hợp lệ, đăng ký gói trước'); newSubscription(memberId); return; }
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
  const rows = subs.map((s) => `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, `${s.start_date} → ${s.end_date}`)}<div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${s.member_id})">Hồ sơ</button><button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${s.id})">Gia hạn</button></div></div>`).join('') || '<p>Chưa có hội viên dùng gói này.</p>';
  openModal(`Hội viên dùng gói ${plan?.name || ''}`, `<div class="list full">${rows}</div>`, async () => {});
}

function openPromotionUsage(promotionId) {
  const promotion = state.promotions.find((p) => p.id === promotionId);
  const subs = state.subscriptions.filter((s) => s.promotion_id === promotionId);
  const rows = subs.map((s) => `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, s.plan_name)}<button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${s.member_id})">Hồ sơ</button></div>`).join('') || '<p>Chưa có lượt dùng khuyến mại này.</p>';
  openModal(`Lượt dùng: ${promotion?.name || ''}`, `<div class="list full">${rows}</div>`, async () => {});
}

async function openMemberDetail(memberId) {
  const detail = await api(`/api/members/${memberId}/detail`);
  const m = detail.member;
  const sub = m.active_subscription;
  const debtInvoice = detail.invoices.find((invoice) => invoice.debt_vnd > 0);
  const recentCheckins = detail.checkins.slice(0, 5).map((c) => `<div class="list-item"><span>${esc(c.checkin_at)} → ${esc(c.checkout_at || 'Đang trong phòng')}</span><span>${c.source === 'face' ? 'Quét mặt' : 'Thủ công'}</span></div>`).join('') || '<p>Chưa có lịch sử ra vào.</p>';
  const recentPayments = detail.payments.slice(0, 5).map((p) => `<div class="list-item"><span>${esc(p.paid_at)}</span><strong>${money(p.amount_vnd)}</strong></div>`).join('') || '<p>Chưa có thanh toán.</p>';
  const subscriptionList = detail.subscriptions.map((s) => `<div class="list-item"><div><strong>${esc(s.plan_name)}</strong><br><small>${esc(s.start_date)} → ${esc(s.end_date)} · ${s.start_date > localDateText(new Date()) ? 'xếp hàng' : esc(s.status)}</small><br><span class="promo-chip${s.promotion_name ? '' : (s.missed_promotions?.length ? ' missed' : '')}">${s.promotion_name ? `🎁 Ngày khuyến mại: ${esc(s.promotion_name)}${s.bonus_days_applied ? ` · +${s.bonus_days_applied} ngày tập` : ''}` : (s.missed_promotions?.length ? `⚠ Ngày có khuyến mại nhưng chưa áp dụng: ${esc(s.missed_promotions.join(', '))}` : 'Ngày thường · không có khuyến mại')}</span></div><div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${s.id})">Gia hạn</button><button class="secondary small-btn" type="button" onclick="closeModal(); changeSubscription(${s.id})">Đổi gói</button></div></div>`).join('') || '<p>Chưa đăng ký gói.</p>';
  const invoiceList = detail.invoices.map((invoice) => `<div class="list-item"><div><strong>${esc(invoice.code)}</strong><br><small>Tổng ${money(invoice.total_vnd)} · Đã trả ${money(invoice.paid_vnd)}${invoice.debt_vnd <= 0 && invoice.last_paid_at ? ` · Đã thanh toán ngày ${esc(String(invoice.last_paid_at).slice(0, 10))}` : invoice.paid_vnd > 0 && invoice.last_paid_at ? ` · Trả gần nhất ${esc(String(invoice.last_paid_at).slice(0, 10))}` : ''}</small></div><div class="actions"><span>${money(invoice.debt_vnd)}</span>${invoice.debt_vnd > 0 ? `<button class="primary small-btn" type="button" onclick="closeModal(); newPayment(${invoice.id})">Thu tiền</button>` : ''}</div></div>`).join('') || '<p>Chưa có hóa đơn.</p>';
  const faceList = detail.face_events.slice(0, 5).map((event) => `<div class="list-item"><span>${esc(event.occurred_at)}</span><span>${event.result === 'accepted' ? 'Đã nhận' : 'Bị từ chối'}</span></div>`).join('') || '<p>Chưa có lượt quét mặt.</p>';
  const attendance = detail.attendance || { total_days: 0, total_visits: 0, days_this_month: 0, visits_this_month: 0, current_streak_days: 0, dates: [] };
  const attendanceList = attendance.dates.slice(0, 14).map((item) => `<div class="list-item"><span>${esc(item.day)}</span><span>${item.visits} lượt · vào ${esc(String(item.first_in).slice(11, 16))}${item.last_out ? ` · ra ${esc(String(item.last_out).slice(11, 16))}` : ' · đang trong phòng'}</span></div>`).join('') || '<p>Chưa có ngày đi tập.</p>';
  const measurements = detail.measurements || [];
  const salesList = (detail.sales || []).map((item) => `<div class="list-item"><span>${esc(item.product_name)} × ${item.quantity}</span><strong>${money(item.total_vnd)}</strong></div>`).join('') || '<p>Chưa mua hàng.</p>';
  const measurementList = measurements.slice(0, 6).map((item, index) => {
    const prev = measurements[index + 1];
    const diff = prev && item.weight_kg && prev.weight_kg ? ` (${Number(item.weight_kg) - Number(prev.weight_kg) >= 0 ? '+' : ''}${(Number(item.weight_kg) - Number(prev.weight_kg)).toFixed(1)}kg)` : '';
    return `<div class="list-item"><span>${esc(item.measured_on)}</span><span>${item.weight_kg ? `${item.weight_kg}kg${diff}` : ''}${item.bmi ? ` · BMI ${item.bmi}` : ''}${item.body_fat_percent ? ` · mỡ ${item.body_fat_percent}%` : ''}</span></div>`;
  }).join('') || '<p>Chưa có chỉ số cơ thể.</p>';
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
        <div class="profile-stat debt"><span>Công nợ</span><strong>${money(m.debt_vnd || 0)}</strong></div>
      </div>
      <div class="actions">
        <button class="primary small-btn" type="button" onclick="closeModal(); newSubscription(${m.id})">Đăng ký / gia hạn gói</button>
        <button class="secondary small-btn" type="button" onclick="closeModal(); ${debtInvoice ? `newPayment(${debtInvoice.id})` : `toast('Hội viên không còn công nợ')`}">Thu tiền</button>
        <button class="secondary small-btn" type="button" onclick="closeModal(); ${detail.open_checkin ? `checkout(${detail.open_checkin.id})` : `quickCheckinMember(${m.id})`}">${detail.open_checkin ? 'Check-out' : 'Check-in'}</button>
        <button class="secondary small-btn" type="button" onclick="showFaceEnroll(state.members.find((x) => x.id === ${m.id}))">Đăng ký mặt</button>
        ${sub ? '' : `<button class="secondary small-btn" type="button" onclick="startTrialPrompt(${m.id})">Cho tập thử</button>`}
        <button class="secondary small-btn" type="button" onclick="addMeasurementPrompt(${m.id})">Nhập chỉ số</button>
        <button class="secondary small-btn" type="button" onclick="editMember(${m.id})">Sửa hồ sơ</button>
      </div>
      <div class="grid two">
        <div><h4>Gói đã đăng ký</h4><div class="list">${subscriptionList}</div></div>
        <div><h4>Hóa đơn / công nợ</h4><div class="list">${invoiceList}</div></div>
        <div><h4>Ra vào gần đây</h4><div class="list">${recentCheckins}</div></div>
        <div><h4>Thanh toán gần đây</h4><div class="list">${recentPayments}</div></div>
        <div><h4>Mua hàng gần đây</h4><div class="list">${salesList}</div></div>
        <div><h4>Quét mặt gần đây</h4><div class="list">${faceList}</div></div>
        <div><h4>Ngày đi tập</h4><p>Đã đi <strong>${attendance.total_days} ngày</strong> (${attendance.total_visits} lượt) · Tháng này ${attendance.days_this_month} ngày · Chuỗi hiện tại ${attendance.current_streak_days} ngày${attendance.last_checkin_at ? ` · Lần cuối ${esc(String(attendance.last_checkin_at).slice(0, 16))}` : ''}</p><div class="list">${attendanceList}</div></div>
        <div><h4>Chỉ số cơ thể</h4><div class="list">${measurementList}</div></div>
      </div>
    </div>`, async () => {});
  document.querySelector('.modal-card')?.classList.add('wide');
}

function enterApp() {
  $('#loginView').classList.add('hidden');
  $('#appView').classList.remove('hidden');
  $('#userInfo').textContent = state.user ? `${state.user.full_name || state.user.username} · ${state.user.role}` : '';
  showPage('dashboard');
  loadAll().catch((error) => { toast(error.message, true); logout(); });
}
function logout() { state.token = ''; state.user = null; localStorage.removeItem('qlgym_token'); localStorage.removeItem('qlgym_user'); $('#appView').classList.add('hidden'); $('#loginView').classList.remove('hidden'); }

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
$('#refreshBtn').addEventListener('click', () => loadAll().catch((e) => toast(e.message, true)));
$('#closeShopBtn').addEventListener('click', async () => {
  const inside = state.checkins.filter((c) => !c.checkout_at).length;
  if (!confirm(`Đóng cửa sẽ check-out tất cả ${inside} người còn trong phòng rồi tắt ứng dụng. Mai mở lại bằng run.bat.`)) return;
  const result = await api('/api/shutdown', { method: 'POST', body: '{}' });
  document.body.innerHTML = `<div style="min-height:100vh;display:grid;place-items:center;background:#f2f6fb;font-family:inherit;text-align:center;padding:24px"><div><h2 style="font-size:26px;margin-bottom:8px">Đã đóng cửa</h2><p style="color:#64748b">Đã check-out ${result.closed} người còn trong phòng.<br>Mai mở lại app bằng run.bat.</p></div></div>`;
});
$('#quickMemberBtn').addEventListener('click', () => { showPage('members'); newMember(); });
$('#quickSubscriptionBtn').addEventListener('click', () => { showPage('members'); toast('Chọn hội viên rồi bấm Đăng ký trong hồ sơ'); });
$('#quickCheckinBtn').addEventListener('click', () => { showPage('checkins'); newCheckin(); });
$('#quickPaymentBtn').addEventListener('click', () => { showPage('payments'); newPayment(); });
$('#logoutBtn').addEventListener('click', logout);
$('#modalClose').addEventListener('click', closeModal);
$('#modal').addEventListener('click', (event) => { if (event.target.id === 'modal') closeModal(); });
$('#memberSearch').addEventListener('input', () => loadAll().catch((e) => toast(e.message, true)));
document.querySelectorAll('#memberFilters button').forEach((btn) => btn.addEventListener('click', () => {
  state.memberFilter = btn.dataset.filter;
  document.querySelectorAll('#memberFilters button').forEach((item) => item.classList.toggle('active', item === btn));
  renderMembers();
}));
document.querySelectorAll('#checkinFilters button').forEach((btn) => btn.addEventListener('click', () => setCheckinFilter(btn.dataset.filter)));

let globalSearchTimer = null;
let globalSearchResults = [];
function renderGlobalSearchResults() {
  const box = $('#globalSearchResults');
  if (!globalSearchResults.length) { box.classList.add('hidden'); box.innerHTML = ''; return; }
  box.innerHTML = globalSearchResults.map((m) => `<button type="button" class="global-search-item" onclick="selectGlobalSearchMember(${m.id})">${memberCell(m.full_name, m.code, m.avatar_path, m.phone)}</button>`).join('');
  box.classList.remove('hidden');
}
function selectGlobalSearchMember(memberId) {
  $('#globalSearchResults').classList.add('hidden');
  $('#globalSearch').value = '';
  openMemberDetail(memberId);
}
$('#globalSearch').addEventListener('input', (event) => {
  const query = event.target.value.trim();
  clearTimeout(globalSearchTimer);
  if (!query) { globalSearchResults = []; renderGlobalSearchResults(); return; }
  globalSearchTimer = setTimeout(async () => {
    try {
      globalSearchResults = (await api(`/api/members?q=${encodeURIComponent(query)}`)).slice(0, 8);
      renderGlobalSearchResults();
    } catch (error) { toast(error.message, true); }
  }, 250);
});
$('#globalSearch').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && globalSearchResults.length) selectGlobalSearchMember(globalSearchResults[0].id);
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.global-search')) $('#globalSearchResults').classList.add('hidden');
});
$('#dahahiForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  data.enabled = form.elements.enabled.checked;
  data.poll_minutes = Number(data.poll_minutes || 10);
  try {
    state.dahahiSettings = await api('/api/settings/dahahi', { method: 'PUT', body: JSON.stringify(data) });
    renderKiosk();
    toast('Đã lưu kết nối DAHAHI');
  } catch (error) { toast(error.message, true); }
});
$('#simulateScanBtn').addEventListener('click', async () => {
  const member = state.members.find((m) => m.id === Number($('#simulateMember').value));
  if (!member) { toast('Chưa có hội viên để quét thử'); return; }
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: member.face_code || member.code }) });
  state.lastFaceEventId = null;
  await loadAll();
  toast('Đã gửi lượt quét giả lập');
});
$('#simulateUnknownBtn').addEventListener('click', async () => {
  const code = `FACE-${Math.floor(1000 + Math.random() * 9000)}`;
  await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code }) });
  state.lastFaceEventId = null;
  await loadAll();
  toast('Đã gửi mặt lạ giả lập');
});
let cameraStream = null;
$('#openCameraBtn').addEventListener('click', async () => {
  try {
    cameraStream = await navigator.mediaDevices.getUserMedia({ video: true });
    $('#cameraVideo').srcObject = cameraStream;
    $('#cameraBox').classList.remove('hidden');
  } catch {
    toast('Không mở được camera. Kiểm tra quyền camera của trình duyệt.');
  }
});
$('#closeCameraBtn').addEventListener('click', () => {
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
  state.lastFaceEventId = null;
  await loadAll();
  toast(member ? 'Đã quét bằng camera laptop' : 'Đã nhận mặt từ camera, bấm Thêm hội viên để nhập tên');
});
$('#dahahiSyncBtn').addEventListener('click', async () => {
  try {
    const result = await api('/api/dahahi/sync', { method: 'POST', body: '{}' });
    await loadAll();
    toast(result.status || 'Đã đồng bộ DAHAHI');
  } catch (error) { toast(error.message, true); }
});
$('#checkinSearch').addEventListener('input', () => loadAll().catch((e) => toast(e.message, true)));
$('#newMemberBtn').addEventListener('click', newMember);
$('#newPlanBtn').addEventListener('click', newPlan);
$('#newPromotionBtn').addEventListener('click', newPromotion);
$('#newSubscriptionBtn').addEventListener('click', newSubscription);
$('#newPaymentBtn').addEventListener('click', newPayment);
$('#newCheckinBtn').addEventListener('click', newCheckin);
$('#newTrainerBtn').addEventListener('click', newTrainer);
$('#newClassBtn').addEventListener('click', newClass);
$('#newProductBtn').addEventListener('click', newProduct);
$('#newSaleBtn').addEventListener('click', () => newSale());
$('#newPtSessionBtn').addEventListener('click', newPtSession);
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
setInterval(() => { pollFaceEvents().catch(() => {}); }, 2500);
if (state.token) enterApp();
