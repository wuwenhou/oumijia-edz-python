# SQLite schema — Phase 1
Migrations v1 → v2 chạy trong BEGIN IMMEDIATE; PRAGMA user_version. WAL, synchronous FULL, busy timeout 5000 ms, foreign keys ON. Legacy DB không có user_version và có bảng bị từ chối; không tự nhập lại vì message ID cũ thiếu source chat.
- sources: chat_id PK, enabled, checkpoint.
- source_files: PK(chat_id,message_id), tên/loại/kích thước.
- jobs: unique(chat_id,message_id,stage), state, token, path.
- destination: một chat đích cố định, complete, highwater; không trùng nguồn.
- parts: PK(part_key), key manifest chính xác, không lấy tên file làm key.
- outputs: một output cho mỗi source message/part, SHA-256 chỉ kiểm tra nội dung.
- publish: PK(part_key), token unique, destination_id, output_id, state.
- receipts: PK(destination_id,message_id,part_key), phân biệt inventory/upload.
- inventory_unresolved: file đích chưa xác minh; chặn hoàn thành inventory.
V2 thêm unresolved/index và đóng lại gate inventory. Chỉ caller tin cậy mới được xác nhận manifest và full history coverage; chưa có adapter xác minh độc lập.
