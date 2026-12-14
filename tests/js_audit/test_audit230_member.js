// Vòng 230 — trạng thái chăm sóc/loại hồ sơ tiếng Việt, chỉ số kèm
// đơn vị, email dán mailto/filler, vé đã hủy hiện đúng nhãn như server.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'leadStatusKey', 'memberKindKey',
  'measurementNumber', 'cleanEmailText', 'dayTicketStatusText']
  .map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

check('lead contacted vn', leadStatusKey('đã liên hệ'), 'contacted');
check('lead contacted plain', leadStatusKey('da lien he'), 'contacted');
check('lead not interested vn', leadStatusKey('không quan tâm'), 'not_interested');
check('lead not contacted vn', leadStatusKey('chưa liên hệ'), '');
check('lead unknown stays empty', leadStatusKey('đang suy nghĩ'), '');
check('kind lead vn', memberKindKey('khách hàng tiềm năng'), 'lead');
check('kind lead short', memberKindKey('tiềm năng'), 'lead');
check('kind member vn', memberKindKey('hội viên'), 'member');
check('weight kg', measurementNumber('70,5 kg', 'weight_kg'), 70.5);
check('weight g', measurementNumber('70000g', 'weight_kg'), 70);
check('height cm', measurementNumber('170cm', 'height_cm'), 170);
check('height m70', measurementNumber('1m70', 'height_cm'), 170);
check('height m decimal', measurementNumber('1.65m', 'height_cm'), 165);
check('fat percent', measurementNumber('15%', 'body_fat_percent'), 15);
check('fat vn', measurementNumber('14 phần trăm', 'body_fat_percent'), 14);
check('wrong unit', measurementNumber('70 cm', 'weight_kg'), 0);
check('email mailto', cleanEmailText('mailto:an@example.com'), 'an@example.com');
check('email spaces', cleanEmailText('binh @example.com'), 'binh@example.com');
check('email filler', cleanEmailText('chi\u3164@example.com'), 'chi@example.com');
check('email angle', cleanEmailText('<em@example.com>'), 'em@example.com');
check('ticket cancelled', dayTicketStatusText({ status: 'cancelled', is_paid: false }), 'đã hủy');
check('ticket unpaid', dayTicketStatusText({ status: 'valid', is_paid: false }), 'chưa thanh toán');
check('ticket paid', dayTicketStatusText({ status: 'valid', is_paid: true }), 'đã thanh toán');

if (failed) process.exit(1);
console.log('audit230 member OK');
