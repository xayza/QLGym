// Vòng 241 — hội viên/lead: khách vé ngày đăng ký gói được chọn
// khuyến mại, xem phải thu/hết hạn và thanh toán luôn/ghi nợ như
// form đăng ký thường, không lặng lẽ ghi nợ toàn bộ.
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
const fn = src.slice(src.indexOf('function convertDayTicketLead'),
  src.indexOf('function renderReports'));
check('promo select', fn.includes('promotionOptions'), true);
check('payment choice', fn.includes('paymentChoiceFields'), true);
check('preview', fn.includes('convertPreview'), true);
check('sends promotion', /promotion_id:/.test(fn), true);
check('settles payment', fn.includes('settleInvoicePayment'), true);
check('preview updater', src.includes('function updateConvertPreview'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit241 convert lead');
