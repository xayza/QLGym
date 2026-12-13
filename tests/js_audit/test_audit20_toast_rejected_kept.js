// Vòng 20: hàng đợi toast cap 5 không được nuốt thông báo rejected
// (hết hạn/bảo lưu/tạm khóa) khi nhiều lượt quét dồn lại.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const start = src.indexOf('function trimScanToastQueue');
if (start < 0) throw new Error('không tìm thấy trimScanToastQueue');
const body = src.slice(start, src.indexOf('\n}\n', start) + 3);
const trimScanToastQueue = eval(`(${body.replace('function trimScanToastQueue', 'function')})`);
const queue = [
  { id: 1, result: 'rejected' },
  { id: 2, result: 'checkin' },
  { id: 3, result: 'checkin' },
  { id: 4, result: 'checkin' },
  { id: 5, result: 'checkin' },
  { id: 6, result: 'checkin' },
  { id: 7, result: 'checkout' },
];
trimScanToastQueue(queue);
if (queue.length !== 5) throw new Error(`hàng đợi còn ${queue.length}, phải đúng 5`);
if (!queue.some((e) => e.id === 1 && e.result === 'rejected')) {
  throw new Error('thông báo rejected bị cắt mất khỏi hàng đợi toast');
}
console.log('Vòng 20 OK: toast rejected được giữ khi cắt hàng đợi');
process.exit(0);
