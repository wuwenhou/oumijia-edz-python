# Bàn giao vận hành OUMIJIA EDZ cho OpenCode — 03/12/2026

## 1. Phạm vi
Repo wuwenhou/oumijia-edz-python, branch chatgpt/edz-phase1-20261202; baseline giao diện 523c21b9a63d4999121295561b72de1983c97cc9. Đây là tài liệu tiếp quản, không phải yêu cầu nâng cấp hoặc khởi động lại. Container thực tế phải được kiểm tra. Mã nghiên cứu edzsplit-rs được lưu riêng, không tự tích hợp.

## 2. Môi trường và đường dẫn
- Ubuntu Server 24.04.5, host oumijia, i5-6200U, RAM 8 GB, SSD 256 GB (thông tin cấu hình đã cung cấp; xác minh thực tế).
- Host checkout /home/oumijia/opencode/EDZ; container opencode có checkout /workspace/EDZ (container Git không đồng nghĩa agent AI đang chạy).
- Runtime Docker edz-v2-production; image oumijia/edz-production-v2:<12 ký tự commit>; legacy edz phải dừng. Không chạy edz-v2-metadata cùng production.
- /opt/oumijia/edz/config/edz.env chứa cấu hình bí mật, không in ra. /opt/oumijia/edz/data -> /data, state-v2.sqlite3 (WAL); incoming, work, held, backups. /opt/oumijia/edz/held -> /data/held.
- Splitter đang cài /opt/oumijia/edz/source/vendor/edzsplit/edzsplit. Kiểm hash/version trước thay, không tự dùng nghiên cứu create.
- Container giới hạn 5 GiB RAM, 2 CPU, read-only rootfs, restart unless-stopped, log rotation 20 MiB ×5.
- Backup trước cutover: /opt/oumijia/edz/acceptance-backups; backup SQLite hàng tuần trong /data/backups (runtime kiểm tra mỗi giờ, integrity/foreign_key_check).
- Cấu hình đang chạy theo start script: MAX_GROUP_GIB=150, reserve 20 GiB, processing headroom 8 GiB. Yêu cầu cũ từng là 60 GB; đây là chênh lệch cần chủ sở hữu xác nhận trước khi đổi.
- Source backup host timer hiện thiết kế hàng tháng + /backup thủ công, chưa xác nhận cài đặt thực tế. Yêu cầu cũ hàng tuần chưa được đáp ứng đầy đủ; không tự đổi lịch hay upload dữ liệu/bí mật.

## 3. Trạng thái quan sát gần nhất (15:40–15:41, 03/12/2026)
Ảnh Control Center của chủ hệ thống: download 0 active, 84 done, 1263 queued, 0 held; publish 1893 posted, 4 preparing/sending, 27 ambiguous, 0 held, 19048 tên đủ điều kiện chờ đăng; upload bật, khoảng gửi 12s, không có cooldown đang hiệu lực tại thời điểm ảnh. Bot 1/2/3/4 lần lượt 454/486/480/473 posted. Không suy diễn đây là trạng thái hiện tại. Các trang downloads/publish đã xuất hiện trên Telegram; chưa xác nhận tất cả 16 trang hoặc nút điều khiển thực tế. 0 active download có thể do backpressure/disk/cooldown/pause/quy hoạch volume; cần xem dữ liệu chứ không kết luận lỗi. Không coi 27 ambiguous là 27 file chắc chắn gửi thất bại.

## 4. Module chính
production_runtime_v2.py: preflight, supervisor, workers, report, weekly SQLite backup.
state_v2.py: schema, migration, transaction, recovery; filename_inventory_v2.py: reuse, delta, caption queue, normalized publication name.
source_scanner.py / telegram_read_v2.py / download_manager.py / volume_runtime_v2.py: metadata-only nguồn, tải resume, volume plan.
processor_v2.py: direct split và archive member nguyên bản.
publisher_v2.py / telegram_publish_transport_v2.py / bot_api_runtime_v2.py / update_publisher.py: claim, pacing, positive proof, reconcile, manual update.
cleanup_v2.py / scratch_cleanup.py / held_export.py: journal, cleanup an toàn, export HELD.
control_v2.py / control_dashboard_v2.py: phân quyền, callback, xác nhận và 16 trang tiếng Việt.
scripts/start_production_v2.sh: build từ Git commit, smoke tests offline, backup exclusive, thay container. Không chạy để chỉ cập nhật tài liệu.

## 5. Chẩn đoán
Chạy bash scripts/inspect_production.sh từ checkout có Docker access. Nếu user thường không có quyền Docker, báo yêu cầu chủ hệ thống chạy bằng sudo; không lấy mật khẩu.
Đọc trạng thái container, tài nguyên, log giới hạn, SQLite mode=ro. Không chạy integrity_check nặng trên DB đang hoạt động; dùng bản backup/copy có kiểm chứng.
- SQLite OperationalError: lấy sqlite_errorname/detail; kiểm writer lock, I/O, dung lượng, transaction dài. Không xóa WAL/SHM hay DB.
- FloodWait: xem flood_until, đợi đúng giới hạn; không reset thời gian chờ.
- Ambiguous: phân biệt trước send có bằng chứng chắc chắn với sau send chưa xác nhận; kiểm token/candidate ID, receipts; đối soát chậm, không đăng lại mù.
- Download idle: xem reserved bytes, free disk, paused, retry_at, group plan, process/ready backlog; không tự xóa file.
- Archive/EDZ lỗi: giữ HELD, kiểm loại, dung lượng, manifest, complete multipart; báo đúng nguyên nhân.
- Control Bot: xem callback polling, quyền admin, Bot API errors; giữ command audit; không tự cấp thêm người dùng.
- Backup: kiểm file backup và báo kết quả, không tuyên bố có backup GitHub khi host timer chưa xác nhận.
- Worker mất kết nối: xem heartbeat/log, restart chỉ theo quy trình đã được chủ hệ thống cho phép.

## 6. Sửa và triển khai
Ưu tiên bản vá nhỏ + test. Kiểm branch, HEAD, git status và image đang chạy. Không chạy nhiều agent cùng sửa một checkout. Giữ ảnh Docker cũ và backup cùng schema, kiểm không có tác vụ active/ambiguous bị mất bằng chứng. Không restore SQLite cũ lên dữ liệu mới có remote publication sau snapshot; đối soát và kế hoạch riêng.
Kiểm thử offline hiện có: python -m unittest discover -s tests -p 'test_filename_policy_smoke.py' -v trong image/copy không có credentials, không kết nối Telegram. Chạy test module liên quan, không tuyên bố full-suite pass nếu chưa chạy. Script build hiện chạy smoke trước stop, nhưng có thể lỗi sau stop; chuẩn bị rollback trước, không tự restore DB.
Chỉ khi owner duyệt cutover, dùng đúng script start_production_v2.sh với hai Reader ID đã được owner cấu hình (đọc giá trị hiện hành tại host, không đưa lên GitHub). Không chạy lại login hoặc nhập token khi không cần.
Sau cutover: inspect image/restarts, bot preflight, filename_ready true sau delta, upload đúng operator policy, posted tăng, không trùng, cleanup có proof, queue tiến triển, kiểm dung lượng và 16 trang UI. Theo dõi ít nhất đủ khoảng quan sát để phân biệt restart và steady state.

## 7. Backlog — chỉ triển khai khi cần
P0 sự cố thực tế: disk/backpressure, ambiguous cũ, SQLite contention, mất kết nối. P1 hoàn thiện notify outbox/digest chống spam, thông báo hoàn thành nguồn, đo tốc độ thực 1h/24h từ timestamp xác nhận, CPU/ETA khi có mẫu, hiển thị reservation và volume waiting; phân biệt số liệu tích lũy với hiện tại. P2 manual update tên-file cần kiểm end-to-end, source/control overlap cần kiểm, backup host lịch tuần và restore rehearsal. P3 nghiên cứu EDZ Factory riêng, không thay đổi runtime.
Tài liệu docs/CONTROL_CENTER_ROLLOUT.md là thiết kế giao diện; các chức năng chưa kiểm thử không được gắn PASS.

## 8. OpenCode
Đọc AGENTS.md và tài liệu này mỗi phiên mới. Bước đầu chỉ kiểm tra đọc, lập báo cáo sức khỏe và đề xuất bản vá có bằng chứng nếu có lỗi. Không tự khởi động lại, không triển khai docs-only commit, không dùng model trả phí nếu chưa được chủ hệ thống yêu cầu. Khi cần sửa, owner cấp quyền/duyệt cutover cụ thể. OpenCode không phải service 24/7; runtime tiếp tục độc lập.
