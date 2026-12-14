// Vòng 239 — chọn khuyến mại: nhãn Hết hạn trong danh sách phải
// tính từ ngày bắt đầu đã chọn (không phải hôm nay), đổi ngày bắt
// đầu phải làm mới danh sách giữ lựa chọn của lễ tân.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('start date change refreshes promotions',
  /name="start_date"[^>]*onchange="updateSubscriptionPreview\(true/.test(src), true);
const previewFn = src.slice(src.indexOf('function updateSubscriptionPreview'),
  src.indexOf('function newSubscription'));
check('refresh passes chosen start',
  /promotionOptions\(keepPromotionId, memberId, planId, '', chosenStart\)/.test(previewFn), true);

if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit239 promotion select');
