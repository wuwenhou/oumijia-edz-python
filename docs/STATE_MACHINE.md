# State machine — Phase 1
Scan: catalog và checkpoint commit trong cùng transaction; rollback toàn bộ khi page lỗi. Source ID kép chống xung đột.
Download: queued → active (claim token) → done hoặc held. Tối đa 3 active; ưu tiên nhỏ trước; file đơn >60 GiB held.
Process: queued → active → done; ghi outputs và done trong cùng transaction. Multipart bị chặn xử lý qua đường standalone; group manager chưa viết.
Publish: gate inventory chưa complete hoặc còn unresolved thì chặn; claim theo Part unique trong BEGIN IMMEDIATE. claimed → posted chỉ khi caller cung cấp receipt đúng Part; receipt và posted commit cùng transaction.
Crash recovery exclusive: chỉ gọi sau khi dừng mọi worker. Job active → queued, token cũ mất hiệu lực. claimed → ambiguous, không tự retry. Đối soát receipt trước khi posted.
Chưa có cleanup thực, lease heartbeat, disk reservation, FloodWait, explicit UPDATE FILE hay adapter Telegram; không sử dụng APIs để chạy production lúc này.
