# RC27 — Bỏ khoảng gửi chung, giữ Publisher độc lập

## Phạm vi

- ACK mode dùng bốn worker Publisher độc lập.
- Mỗi slot tiếp tục tuân theo `EDZ_BOT_INTERVAL_SECONDS` / `/botdelay`; mặc định 0,5 giây.
- `SendPacer` ở ACK mode chỉ kiểm tra admission, không dùng mutex chung, không đợi hoặc cập nhật `scanner_control.next_send`.
- `/benchmark` hiển thị `Khoảng gửi chung: TẮT`.
- `/limit` không còn thay đổi shared interval; nhập số/auto/max/reset sẽ bị từ chối và hướng dẫn dùng `/botdelay`.

## Giữ nguyên

- FloodWait / FloodPremiumWait / SlowMode cooldown thực tế vẫn được ghi vào SQLite và tôn trọng trước khi nhận việc/gửi.
- Pause, publish policy, kiểm tra filename readiness, proof hold và queue backpressure vẫn hoạt động.
- Không tự retry một lần gửi không rõ kết quả; ACK -> SQLite -> Cleanup không thay đổi.
- Luồng không-ACK giữ nguyên shared pacing cũ.

## Kiểm thử

`tests/test_independent_publish_v27.py` kiểm tra bốn slot có thể vượt qua admission đồng thời, bot khác không bị khoảng nghỉ của slot trước chặn, FloodWait/proof hold vẫn được giữ, status và lệnh điều khiển phản ánh đúng chế độ. Một test riêng xác nhận non-ACK legacy mode không đổi.

Không có Telegram live post trong CI. RC27 cần build và cutover có backup trên host trước khi chạy Production.
