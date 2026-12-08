// Vòng 8 D6: tên file CSV tải về phải có ngày (định dạng địa phương).
// exportCsv dùng link.download cho blob nên tên file lấy từ JS, không phải header.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const start = src.indexOf('async function exportCsv');
if (start < 0) throw new Error('không tìm thấy exportCsv');
const body = src.slice(start, src.indexOf('\n}\n', start));
if (!/link\.download\s*=.*localDateText|link\.download\s*=.*toISOString|link\.download\s*=.*getFullYear/.test(body)) {
  throw new Error('tên file CSV xuất ra không có ngày: ' + body);
}
console.log('D6 OK: tên file CSV có ngày địa phương');
process.exit(0);
