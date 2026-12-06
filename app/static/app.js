const state = {
  token: localStorage.getItem('qlgym_token') || '',
  user: JSON.parse(localStorage.getItem('qlgym_user') || 'null'),
  page: 'kiosk',
  members: [],
  plans: [],
  promotions: [],
  subscriptions: [],
  invoices: [],
  payments: [],
  checkins: [],
  faceEvents: [],
  deviceInfo: null,
  lastScan: null,
};

const $ = (selector) => document.querySelector(selector);
const money = (value) => `${Number(value || 0).toLocaleString('vi-VN')}đ`;
const statusText = { active: 'Đang tập', expired: 'Hết hạn', locked: 'Tạm khóa', paid: 'Đã thanh toán', partial: 'Thanh toán một phần', unpaid: 'Chưa thanh toán', changed: 'Đã đổi gói', cancelled: 'Đã hủy' };
const pageMeta = {
  kiosk: ['Điểm danh tự động', 'Hội viên đến quét mặt là xong, màn hình hiện đúng người và thông tin.'],
  dashboard: ['Tổng quan', 'Theo dõi nhanh tình hình phòng tập hôm nay.'],
  members: ['Hội viên', 'Thêm, sửa, tìm kiếm và theo dõi trạng thái hội viên.'],
  plans: ['Gói tập', 'Quản lý giá, thời hạn và số buổi của từng gói.'],
  promotions: ['Khuyến mại', 'Set chương trình theo ngày, giảm giá hoặc tặng thêm gói tập.'],
  subscriptions: ['Đăng ký gói', 'Đăng ký, gia hạn, đổi gói và xem lịch sử.'],
  payments: ['Thanh toán', 'Thu tiền, theo dõi hóa đơn và công nợ.'],
  checkins: ['Điểm danh', 'Check-in/check-out và lịch sử ra vào.'],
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
  const response = await fetch(path, { ...options, headers });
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

async function loadAll() {
  const [members, plans, promotions, subscriptions, invoices, payments, checkins, faceEvents, deviceInfo] = await Promise.all([
    api(`/api/members?q=${encodeURIComponent($('#memberSearch')?.value || '')}`),
    api('/api/plans'),
    api('/api/promotions'),
    api('/api/subscriptions'),
    api('/api/invoices'),
    api('/api/payments'),
    api(`/api/checkins?q=${encodeURIComponent($('#checkinSearch')?.value || '')}`),
    api('/api/face-events'),
    api('/api/device-info'),
  ]);
  Object.assign(state, { members, plans, promotions, subscriptions, invoices, payments, checkins, faceEvents, deviceInfo });
  renderAll();
}

async function renderDashboard() {
  const data = await api('/api/dashboard');
  const stats = [
    ['Tổng hội viên', data.total_members],
    ['Đang tập', data.active_members],
    ['Hết hạn', data.expired_members],
    ['Check-in hôm nay', data.checkins_today],
    ['Doanh thu hôm nay', money(data.revenue_today_vnd)],
    ['Doanh thu tháng', money(data.revenue_month_vnd)],
    ['Hội viên mới tháng này', data.new_members_month],
    ['Tạm khóa', data.locked_members],
  ];
  $('#statGrid').innerHTML = stats.map(([label, value]) => `<article class="stat"><span>${label}</span><strong>${value}</strong></article>`).join('');
  $('#expiringList').innerHTML = data.expiring_soon.length ? data.expiring_soon.map((item) => `<div class="list-item"><div><strong>${esc(item.member_name)}</strong><br><small>${esc(item.member_code)} · ${esc(item.plan_name)}</small></div><span>${esc(item.end_date)}</span></div>`).join('') : '<p>Không có gói sắp hết hạn trong 7 ngày.</p>';
  $('#popularPlans').innerHTML = data.popular_plans.length ? data.popular_plans.map((item) => `<div class="list-item"><strong>${esc(item.name)}</strong><span>${item.total} lượt đăng ký</span></div>`).join('') : '<p>Chưa có gói tập.</p>';
  $('#activePromotions').innerHTML = data.active_promotions.length ? data.active_promotions.map((item) => `<div class="list-item"><div><strong>${esc(item.name)}</strong><br><small>${esc(item.start_date)} → ${esc(item.end_date)}</small></div><span>${esc(promotionBenefit(item))}</span></div>`).join('') : '<p>Không có khuyến mại đang chạy.</p>';
}

function renderMembers() {
  table($('#membersTable'), ['Hội viên', 'Liên hệ', 'Trạng thái', 'Gói hiện tại', 'Thao tác'], state.members.map((m) => `
    <tr>
      <td><strong>${esc(m.full_name)}</strong><br><small>${esc(m.code)}</small></td>
      <td>${esc(m.phone)}<br><small>${esc(m.email || '')}${m.face_external_id ? ` · Mặt: ${esc(m.face_external_id)}` : ''}</small></td>
      <td>${badge(m.status)}</td>
      <td>${m.active_subscription ? `${esc(m.active_subscription.plan_name)}<br><small>đến ${esc(m.active_subscription.end_date)}</small>` : 'Chưa có gói hợp lệ'}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="editMember(${m.id})">Sửa</button><button class="danger small-btn" onclick="deleteMember(${m.id})">Xóa</button></div></td>
    </tr>`));
}

function renderPlans() {
  table($('#plansTable'), ['Gói tập', 'Giá', 'Thời hạn', 'Số buổi', 'Thao tác'], state.plans.map((p) => `
    <tr><td><strong>${esc(p.name)}</strong><br><small>${esc(p.description || '')}</small></td><td>${money(p.price_vnd)}</td><td>${p.duration_months} tháng</td><td>${p.session_limit || 'Không giới hạn'}</td>
    <td><div class="actions"><button class="secondary small-btn" onclick="editPlan(${p.id})">Sửa</button><button class="danger small-btn" onclick="deletePlan(${p.id})">Xóa</button></div></td></tr>`));
}

function renderPromotions() {
  table($('#promotionsTable'), ['Chương trình', 'Thời gian', 'Áp dụng', 'Ưu đãi', 'Trạng thái', 'Thao tác'], state.promotions.map((p) => `
    <tr><td><strong>${esc(p.name)}</strong></td><td>${esc(p.start_date)} → ${esc(p.end_date)}</td><td>${esc(p.plan_name || 'Tất cả gói')}</td><td>${esc(promotionBenefit(p))}</td><td>${promotionBadge(p.status)}</td>
    <td><div class="actions"><button class="secondary small-btn" onclick="editPromotion(${p.id})">Sửa</button><button class="danger small-btn" onclick="deletePromotion(${p.id})">Xóa</button></div></td></tr>`));
}

function renderSubscriptions() {
  table($('#subscriptionsTable'), ['Hội viên', 'Gói', 'Thời gian', 'Buổi', 'Khuyến mại', 'Trạng thái', 'Thao tác'], state.subscriptions.map((s) => `
    <tr><td><strong>${esc(s.member_name)}</strong><br><small>${esc(s.member_code)}</small></td><td>${esc(s.plan_name)}</td><td>${esc(s.start_date)} → ${esc(s.end_date)}</td><td>${s.sessions_total ? `${s.sessions_used}/${s.sessions_total}` : 'Không giới hạn'}</td><td>${esc(s.promotion_name || '')}</td><td>${badge(s.status)}</td>
    <td><div class="actions"><button class="secondary small-btn" onclick="renewSubscription(${s.id})">Gia hạn</button><button class="secondary small-btn" onclick="changeSubscription(${s.id})">Đổi gói</button></div></td></tr>`));
}

function renderPayments() {
  table($('#invoicesTable'), ['Hội viên', 'Gói', 'Tổng', 'Giảm', 'Đã thu', 'Công nợ', 'Trạng thái'], state.invoices.map((i) => `
    <tr><td><strong>${esc(i.member_name)}</strong><br><small>${esc(i.member_code)}</small></td><td>${esc(i.plan_name || '')}${i.promotion_name ? `<br><small>${esc(i.promotion_name)}</small>` : ''}</td><td>${money(i.total_vnd)}</td><td>${money(i.discount_vnd)}</td><td>${money(i.paid_vnd)}</td><td>${money(i.debt_vnd)}</td><td>${badge(i.status)}</td></tr>`));
  table($('#paymentsTable'), ['Hội viên', 'Số tiền', 'Phương thức', 'Thời gian'], state.payments.map((p) => `
    <tr><td><strong>${esc(p.member_name)}</strong><br><small>${esc(p.member_code)}</small></td><td>${money(p.amount_vnd)}</td><td>${p.method === 'cash' ? 'Tiền mặt' : 'Chuyển khoản'}</td><td>${esc(p.paid_at)}</td></tr>`));
}

function renderCheckins() {
  table($('#checkinsTable'), ['Hội viên', 'Gói', 'Vào', 'Ra', 'Nguồn', 'Thao tác'], state.checkins.map((c) => `
    <tr><td><strong>${esc(c.member_name)}</strong><br><small>${esc(c.member_code)}</small></td><td>${esc(c.plan_name || '')}</td><td>${esc(c.checkin_at)}</td><td>${esc(c.checkout_at || 'Đang trong phòng')}</td><td>${c.source === 'face' ? 'Quét mặt' : 'Thủ công'}</td>
    <td>${c.checkout_at ? '' : `<button class="secondary small-btn" onclick="checkout(${c.id})">Check-out</button>`}</td></tr>`));
}

function initials(name) {
  return String(name || '?').trim().split(/\s+/).slice(-2).map((part) => part[0]).join('').toUpperCase();
}

function renderScanResult() {
  const el = $('#scanResult');
  if (!el) return;
  const result = state.lastScan;
  if (!result) {
    el.className = 'scan-result waiting';
    el.textContent = 'Đang chờ quét mặt...';
    return;
  }
  const member = result.member;
  el.className = `scan-result ${result.accepted ? 'accepted' : 'rejected'}`;
  if (!member) {
    el.textContent = result.message;
    return;
  }
  const sub = member.active_subscription;
  const avatar = member.avatar_path ? `<img src="${esc(member.avatar_path)}" alt="" />` : esc(initials(member.full_name));
  el.innerHTML = `<div class="scan-person"><div class="scan-avatar">${avatar}</div><div>${esc(result.message)}<small>${esc(member.full_name)} · ${esc(member.code)} · ${esc(member.phone)}</small><small>${sub ? `${esc(sub.plan_name)} · đến ${esc(sub.end_date)}` : 'Không có gói hợp lệ'} · ${esc(statusText[member.status] || member.status)}</small></div></div>`;
}

function renderKiosk() {
  const clock = $('#kioskClock');
  if (clock) clock.textContent = new Date().toLocaleString('vi-VN');
  renderScanResult();
  const recent = $('#kioskRecent');
  if (recent) {
    recent.innerHTML = state.checkins.slice(0, 10).length ? state.checkins.slice(0, 10).map((c) => `<div class="list-item"><div><strong>${esc(c.member_name)}</strong><br><small>${esc(c.member_code)} · ${esc(c.plan_name || '')}</small></div><span>${c.checkout_at ? 'Đã ra' : 'Đang tập'}<br><small>${esc(c.checkin_at)}</small></span></div>`).join('') : '<p>Chưa có lượt ra vào.</p>';
  }
  const info = $('#deviceInfo');
  if (info) {
    const url = state.deviceInfo?.webhook_urls?.[0] || '';
    info.textContent = url ? `Máy quét cùng LAN gửi về: ${url}` : '';
  }
  const input = $('#faceIdentifier');
  if (input && state.page === 'kiosk' && document.activeElement !== input) input.focus();
}

function renderAll() {
  renderMembers(); renderPlans(); renderPromotions(); renderSubscriptions(); renderPayments(); renderCheckins(); renderKiosk();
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
  if (page === 'kiosk') renderKiosk();
}

function openModal(title, fieldsHtml, onSubmit) {
  $('#modalTitle').textContent = title;
  const form = $('#modalForm');
  form.innerHTML = `<div class="form-grid">${fieldsHtml}</div><button class="primary" type="submit">Lưu</button>`;
  $('#modal').classList.remove('hidden');
  form.onsubmit = async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    document.querySelectorAll('#modalForm input[type="checkbox"]').forEach((input) => { data[input.name] = input.checked; });
    try { await onSubmit(data); closeModal(); await loadAll(); toast('Đã lưu'); }
    catch (error) { toast(error.message, true); }
  };
}

function closeModal() { $('#modal').classList.add('hidden'); }
function memberOptions(selected = '') { return state.members.map((m) => `<option value="${m.id}" ${String(m.id) === String(selected) ? 'selected' : ''}>${esc(m.full_name)} (${esc(m.code)})</option>`).join(''); }
function planOptions(selected = '') { return state.plans.filter((p) => p.is_active).map((p) => `<option value="${p.id}" ${String(p.id) === String(selected) ? 'selected' : ''}>${esc(p.name)} - ${money(p.price_vnd)}</option>`).join(''); }
function invoiceOptions() { return state.invoices.filter((i) => i.debt_vnd > 0).map((i) => `<option value="${i.id}">${esc(i.member_name)} - còn nợ ${money(i.debt_vnd)}</option>`).join(''); }
function promotionOptions() { return `<option value="">Không áp dụng</option>` + state.promotions.filter((p) => p.status === 'active').map((p) => `<option value="${p.id}">${esc(p.name)} - ${esc(promotionBenefit(p))}</option>`).join(''); }
function planOptionsWithAll(selected = '') { return `<option value="">Tất cả gói</option>` + state.plans.map((p) => `<option value="${p.id}" ${String(p.id) === String(selected) ? 'selected' : ''}>${esc(p.name)}</option>`).join(''); }

function memberForm(member = {}) {
  return `
    <label>Họ tên<input name="full_name" value="${esc(member.full_name || '')}" required /></label>
    <label>Số điện thoại<input name="phone" value="${esc(member.phone || '')}" required /></label>
    <label>Email<input name="email" value="${esc(member.email || '')}" /></label>
    <label>Giới tính<input name="gender" value="${esc(member.gender || '')}" placeholder="Nam/Nữ" /></label>
    <label>Ngày sinh<input name="birth_date" type="date" value="${esc(member.birth_date || '')}" /></label>
    <label>Ảnh đại diện (đường dẫn)<input name="avatar_path" value="${esc(member.avatar_path || '')}" /></label>
    <label>Mã trên máy quét mặt<input name="face_external_id" value="${esc(member.face_external_id || '')}" placeholder="Để trống nếu dùng mã hội viên" /></label>
    <label class="full">Địa chỉ<input name="address" value="${esc(member.address || '')}" /></label>
    <label class="full">Ghi chú<textarea name="note">${esc(member.note || '')}</textarea></label>
    <label class="checkbox full"><input name="is_locked" type="checkbox" ${member.is_locked ? 'checked' : ''} /> Tạm khóa hội viên</label>`;
}
function newMember() { openModal('Thêm hội viên', memberForm(), (data) => api('/api/members', { method: 'POST', body: JSON.stringify(data) })); }
function editMember(id) { const m = state.members.find((x) => x.id === id); openModal('Sửa hội viên', memberForm(m), (data) => api(`/api/members/${id}`, { method: 'PUT', body: JSON.stringify(data) })); }
async function deleteMember(id) { if (!confirm('Xóa hội viên này? Lịch sử vẫn được giữ.')) return; await api(`/api/members/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function planForm(plan = {}) {
  return `
    <label>Tên gói<input name="name" value="${esc(plan.name || '')}" required /></label>
    <label>Giá (VNĐ)<input name="price_vnd" type="number" min="0" value="${esc(plan.price_vnd || '')}" required /></label>
    <label>Thời hạn (tháng)<select name="duration_months">${[1,3,6,12].map((n) => `<option value="${n}" ${Number(plan.duration_months) === n ? 'selected' : ''}>${n} tháng</option>`).join('')}</select></label>
    <label>Số buổi (để trống = không giới hạn)<input name="session_limit" type="number" min="1" value="${esc(plan.session_limit || '')}" /></label>
    <label class="full">Mô tả<textarea name="description">${esc(plan.description || '')}</textarea></label>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${plan.is_active === 0 ? '' : 'checked'} /> Đang bán gói này</label>`;
}
function normalizePlan(data) { data.price_vnd = Number(data.price_vnd); data.duration_months = Number(data.duration_months); data.session_limit = data.session_limit === '' ? null : Number(data.session_limit); return data; }
function newPlan() { openModal('Thêm gói tập', planForm(), (data) => api('/api/plans', { method: 'POST', body: JSON.stringify(normalizePlan(data)) })); }
function editPlan(id) { const p = state.plans.find((x) => x.id === id); openModal('Sửa gói tập', planForm(p), (data) => api(`/api/plans/${id}`, { method: 'PUT', body: JSON.stringify(normalizePlan(data)) })); }
async function deletePlan(id) { if (!confirm('Xóa gói tập này?')) return; await api(`/api/plans/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function promotionForm(promotion = {}) {
  return `
    <label>Tên chương trình<input name="name" value="${esc(promotion.name || '')}" required /></label>
    <label>Áp dụng cho gói<select name="plan_id">${planOptionsWithAll(promotion.plan_id || '')}</select></label>
    <label>Từ ngày<input name="start_date" type="date" value="${esc(promotion.start_date || '')}" required /></label>
    <label>Đến ngày<input name="end_date" type="date" value="${esc(promotion.end_date || '')}" required /></label>
    <label>Loại ưu đãi<select name="benefit_type">
      <option value="discount_percent" ${promotion.benefit_type === 'discount_percent' ? 'selected' : ''}>Giảm theo %</option>
      <option value="discount_fixed" ${promotion.benefit_type === 'discount_fixed' ? 'selected' : ''}>Giảm tiền cố định</option>
      <option value="bonus_days" ${promotion.benefit_type === 'bonus_days' ? 'selected' : ''}>Tặng thêm ngày tập</option>
    </select></label>
    <label>Giá trị giảm (% hoặc VNĐ)<input name="discount_value" type="number" min="0" value="${esc(promotion.discount_value || '')}" /></label>
    <label>Số ngày tặng thêm<input name="bonus_days" type="number" min="0" value="${esc(promotion.bonus_days || '')}" /></label>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${promotion.is_active === 0 ? '' : 'checked'} /> Bật chương trình</label>`;
}
function normalizePromotion(data) { data.plan_id = data.plan_id === '' ? null : Number(data.plan_id); data.discount_value = Number(data.discount_value || 0); data.bonus_days = Number(data.bonus_days || 0); return data; }
function newPromotion() { openModal('Thêm khuyến mại', promotionForm(), (data) => api('/api/promotions', { method: 'POST', body: JSON.stringify(normalizePromotion(data)) })); }
function editPromotion(id) { const p = state.promotions.find((x) => x.id === id); openModal('Sửa khuyến mại', promotionForm(p), (data) => api(`/api/promotions/${id}`, { method: 'PUT', body: JSON.stringify(normalizePromotion(data)) })); }
async function deletePromotion(id) { if (!confirm('Xóa chương trình khuyến mại này?')) return; await api(`/api/promotions/${id}`, { method: 'DELETE' }); await loadAll(); toast('Đã xóa'); }

function newSubscription() {
  openModal('Đăng ký gói', `<label>Hội viên<select name="member_id">${memberOptions()}</select></label><label>Gói tập<select name="plan_id">${planOptions()}</select></label><label>Ngày bắt đầu<input name="start_date" type="date" /></label><label>Khuyến mại<select name="promotion_id">${promotionOptions()}</select></label>`, (data) => api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), plan_id: Number(data.plan_id), start_date: data.start_date, promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }));
}
function renewSubscription(id) { const s = state.subscriptions.find((x) => x.id === id); openModal('Gia hạn gói', `<label>Gói gia hạn<select name="plan_id">${planOptions(s.plan_id)}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions()}</select></label>`, (data) => api(`/api/subscriptions/${id}/renew`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) })); }
function changeSubscription(id) { openModal('Đổi gói', `<label>Gói mới<select name="plan_id">${planOptions()}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions()}</select></label>`, (data) => api(`/api/subscriptions/${id}/change`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) })); }

function newPayment() {
  openModal('Thu tiền', `<label>Hóa đơn<select name="invoice_id">${invoiceOptions()}</select></label><label>Số tiền<input name="amount_vnd" type="number" min="1" required /></label><label>Phương thức<select name="method"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản</option></select></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: Number(data.invoice_id), amount_vnd: Number(data.amount_vnd), method: data.method, note: data.note }) }));
}
function newCheckin() { openModal('Check-in', `<label>Hội viên<select name="member_id">${memberOptions()}</select></label><label>Nguồn<select name="source"><option value="manual">Thủ công</option><option value="face">Quét mặt</option></select></label>`, (data) => api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), source: data.source }) })); }
async function checkout(id) { await api(`/api/checkins/${id}/checkout`, { method: 'POST', body: '{}' }); await loadAll(); toast('Đã check-out'); }

function enterApp() {
  $('#loginView').classList.add('hidden');
  $('#appView').classList.remove('hidden');
  $('#userInfo').textContent = state.user ? `${state.user.full_name || state.user.username} · ${state.user.role}` : '';
  showPage('kiosk');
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
$('#quickMemberBtn').addEventListener('click', () => { showPage('members'); newMember(); });
$('#quickSubscriptionBtn').addEventListener('click', () => { showPage('subscriptions'); newSubscription(); });
$('#quickPaymentBtn').addEventListener('click', () => { showPage('payments'); newPayment(); });
$('#logoutBtn').addEventListener('click', logout);
$('#modalClose').addEventListener('click', closeModal);
$('#modal').addEventListener('click', (event) => { if (event.target.id === 'modal') closeModal(); });
$('#memberSearch').addEventListener('input', () => loadAll().catch((e) => toast(e.message, true)));
$('#checkinSearch').addEventListener('input', () => loadAll().catch((e) => toast(e.message, true)));
$('#newMemberBtn').addEventListener('click', newMember);
$('#newPlanBtn').addEventListener('click', newPlan);
$('#newPromotionBtn').addEventListener('click', newPromotion);
$('#newSubscriptionBtn').addEventListener('click', newSubscription);
$('#newPaymentBtn').addEventListener('click', newPayment);
$('#newCheckinBtn').addEventListener('click', newCheckin);
$('#faceScanForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = $('#faceIdentifier');
  const identifier = input.value.trim();
  if (!identifier) return;
  try {
    state.lastScan = await api('/api/face-events', { method: 'POST', body: JSON.stringify({ identifier }) });
    input.value = '';
    await loadAll();
    renderKiosk();
  } catch (error) {
    state.lastScan = { accepted: false, message: error.message, member: null };
    renderKiosk();
  }
});
setInterval(() => {
  if (!state.token) return;
  if (state.page === 'kiosk') {
    renderKiosk();
    loadAll().catch(() => {});
  }
}, 3000);
if (state.token) enterApp();
