// Vòng 247 — phân quyền: PT chỉ điểm danh, không hiện nút thêm/
// sửa/xóa/đăng ký/gia hạn mà backend sẽ chặn.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
for (const id of ['newMemberBtn', 'newPlanBtn', 'newPromotionBtn',
  'newSubscriptionBtn']) {
  check(`${id} hidden for trainer`,
    new RegExp(`id="${id}"[^>]*data-role-hide="trainer"`).test(html), true);
}
const members = src.slice(src.indexOf('function renderMembers'),
  src.indexOf('function renderPlans'));
check('member write buttons gated',
  (members.match(/trainer/g) || []).length >= 2, true);
const subs = src.slice(src.indexOf('function renderSubscriptions'),
  src.indexOf('function renderPayments'));
check('subscription write buttons gated',
  /isTrainer \? '' :/.test(subs), true);
const plans = src.slice(src.indexOf('function renderPlans'),
  src.indexOf('function renderPromotions'));
check('plan write buttons gated', plans.includes('trainer'), true);
const promos = src.slice(src.indexOf('function renderPromotions'),
  src.indexOf('function renderSubscriptions'));
check('promotion write buttons gated', promos.includes('trainer'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit247 trainer buttons');
