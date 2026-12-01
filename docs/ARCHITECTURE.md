# EDZ Production v2 — kiến trúc phát triển
Trạng thái: PHASE 1, chưa tích hợp runtime. Giữ nguyên CLI v16.3.2.
Host vận hành OpenTunnel và hai container độc lập. OpenCode chỉ bảo trì mã qua Git; không mount dữ liệu hoặc Docker socket EDZ. Một tiến trình EDZ dự kiến quản lý các worker, mỗi worker có kết nối SQLite riêng.
Luồng mục tiêu: file-only source scanner → SQLite catalog → download → selective archive extraction / splitter → validated output → Part registry → hai publisher → confirmed receipt → cleanup.
StateV2 dùng DB mới state-v2.sqlite3, không ghi vào state.sqlite3 cũ. Không có logic gọi Telegram hay xóa file trong module mới.
Chưa cho phép chuyển production; cần thực hiện PHASE 2–9 và xác nhận quyền phân phối dữ liệu, kiểm kê đích thực tế, kiểm thử EPLAN, Python 3.12.
