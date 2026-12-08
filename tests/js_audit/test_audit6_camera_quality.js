// Audit 6: frameQuality — khóa hành vi kiểm tra sáng/nét/chính giữa của camera.
// Trích hàm thật từ app/static/app.js, chạy với canvas/video giả lập.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fnSrc = src.match(/function frameQuality\(video\) \{[\s\S]*?\n\}/)[0];

// Canvas giả: getImageData trả pixel theo hàm gray(x, y) do test cung cấp.
let grayFn = () => 128;
global.document = {
  createElement: () => ({
    width: 0, height: 0,
    getContext: () => ({
      drawImage: () => {},
      getImageData: (x0, y0, w, h) => {
        const data = new Uint8ClampedArray(w * h * 4);
        for (let y = 0; y < h; y++) {
          for (let x = 0; x < w; x++) {
            const i = (y * w + x) * 4;
            const g = Math.max(0, Math.min(255, Math.round(grayFn(x, y))));
            data[i] = g; data[i + 1] = g; data[i + 2] = g; data[i + 3] = 255;
          }
        }
        return { data };
      },
    }),
  }),
};
eval(fnSrc);

function check(name, gray, videoWidth, wantOk, wantMsgPart) {
  grayFn = gray;
  const got = frameQuality({ videoWidth, readyState: 4 });
  const ok = got.ok === wantOk && (!wantMsgPart || got.message.includes(wantMsgPart));
  console.log(`${ok ? 'OK' : 'FAIL'}: ${name} -> ok=${got.ok} "${got.message}"`);
  return ok ? 0 : 1;
}

let failed = 0;
// 1. Camera chưa bật.
failed += check('camera chưa bật', () => 128, 0, false, 'Camera chưa bật');
// 2. Tối (sáng trung bình 30).
failed += check('khung tối', () => 30, 160, false, 'Thiếu sáng');
// 3. Chói (sáng trung bình 240).
failed += check('khung chói', () => 240, 160, false, 'Quá sáng');
// 4. Đủ sáng nhưng mờ đều (không có cạnh) -> nét = 0.
failed += check('mặt mờ đều', () => 128, 160, false, 'Mặt chưa nét');
// 5. Mặt nét chính giữa, nền ngoài trơn tối -> chụp được.
failed += check('mặt nét giữa, nền trơn', (x, y) => {
  const inCenter = x >= 48 && x < 112 && y >= 24 && y < 96;
  if (!inCenter) return 60;
  return (Math.floor(x / 2) % 2 === 0) ? 200 : 120; // cạnh mạnh trong vùng giữa
}, 160, true, 'Mặt đã nét');
// 6. Vùng giữa trơn (không có mặt) dù ngoài có cạnh -> chưa đạt.
failed += check('giữa trơn, ngoài có cạnh', (x, y) => {
  const inCenter = x >= 48 && x < 112 && y >= 24 && y < 96;
  if (inCenter) return 160;
  return (Math.floor(x / 2) % 2 === 0) ? 200 : 40;
}, 160, false, 'chính giữa khung');
// 7. Mặt nét vừa ở giữa (cạnh ~20) dù nền ngoài sắc hơn (~160):
// vẫn chụp được — so sánh cũ từ chối oan và báo sai là mặt chưa ở giữa.
failed += check('mặt ở giữa, nền sắc hơn', (x, y) => {
  const inCenter = x >= 48 && x < 112 && y >= 24 && y < 96;
  if (inCenter) return (Math.floor(x / 2) % 2 === 0) ? 170 : 150;
  return (Math.floor(x / 2) % 2 === 0) ? 200 : 40;
}, 160, true, 'Mặt đã nét');

if (failed) { console.error(`${failed} case(s) FAILED`); process.exit(1); }
console.log('Audit6 camera OK: ngưỡng sáng/nét/chính giữa đúng như thiết kế hiện tại');
