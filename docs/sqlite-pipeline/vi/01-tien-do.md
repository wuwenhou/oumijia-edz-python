# 01 — Tiến độ

Cập nhật: 2026-12-21 (giờ máy chủ).

Draft PR: [#16](https://github.com/wuwenhou/oumijia-edz-python/pull/16)
(nhánh `feat/sqlite-control-pipeline`, chỉ merge sau khi chủ dự án phê duyệt).

## Trạng thái tổng quan

| Hạng mục | Trạng thái |
| --- | --- |
| Mã nguồn `edz_lite` | Hoàn tất, đã chạy được trên máy chủ |
| Bộ test `edz_lite` | 178 passed, 8 skipped ở máy local; toàn repo trên máy chủ: 294 passed, 1 skipped (1 lỗi legacy có sẵn) |
| Test legacy `edzbot` | Không hồi quy; 1 lỗi có sẵn (xem bên dưới) |
| Pha 0: import / reconcile / export / plan / preview / status | Hoàn tất trên dữ liệu thật |
| Chạy live Telegram | `row:1` (1.008 part) + `row:2` (161 part trùng) xong; container `edz-lite` đang chạy production với 4 bot đăng song song; `duplicate_parts` đã backfill 500 dòng |

## Đã hoàn thành

### Môi trường (máy chủ)

- Ubuntu, Python 3.12.3, SQLite 3.45.1, git 2.43, `gh` đã đăng nhập.
- Repo sạch `/home/oumijia/edz-lite/repo` trên nhánh `feat/sqlite-control-pipeline`.
- venv `/home/oumijia/edz-lite/venv`: openpyxl 3.1.5, pytest 9.2.0,
  telethon 1.46.0 (chỉ để chạy bộ test legacy).
- Công cụ: `/home/oumijia/edz-lite/bin/edzsplit`, `/home/oumijia/edz-lite/vendor/p7zip/{7z,7z.so}`.

### Phân tích dữ liệu nguồn (chỉ đọc)

Workbook `SQ_Lite_EDZ_2026-12-19.xlsx`
(SHA-256 `a436bed70ff05f7cacbdb3f6d38e13ad58e7698dc00dfb0a8ebdcd148bad0131`):

- Downloads: 15.247 dòng, STT 1..15.248 (thiếu 21), loại: EDZ 14.472,
  7z nhiều phần 445, 7z đơn 281, Khác 49.
- 25 bộ 7z nhiều phần đầy đủ liên tục 001..N; 276 nhóm tên trùng (552 dòng);
  5.769 dòng (5.547 tên) đã có trong Uploads.
- Uploads: 396.710 dòng, toàn bộ chat đích `-1004349174061`; 6.761 nhóm trùng
  chuẩn hóa (trùng chính xác); không có biến thể hoa thường/Unicode;
  62.891 ghi chú NULL; 4 giá trị trạng thái legacy.
- Message ID lớn nhất theo chat trong Downloads:
  `-1004306762566` 4054, `-1002332717534` 14056, `-1001188194766` 1993.

### Mã nguồn và test

- Gói `edz_lite/`: `constants`, `names`, `db`, `excel`, `tools`, `planner`,
  `transport`, `telethon_transport`, `sender_pool`, `scanner`, `processor`,
  `notify`, `control`, `cli`, `__main__`.
- Test: `test_names`, `test_db_schema`, `test_excel_roundtrip`, `test_planner`,
  `test_processor`, `test_sender_pool`, `test_scanner`, `test_tools`,
  `test_tools_integration`, `test_notify`, `test_control`, `test_watchdog`,
  `test_cli`, fixtures `synthetic-two-parts.b64` (EDZ 2 phần tổng hợp do
  `edzsplit selftest` tạo, lưu base64 vì thư mục tạm của selftest tự xóa).

### Pha 0 — chạy khô trên dữ liệu thật (2026-12-19)

DB: `/home/oumijia/edz-lite/data/control.sqlite3`.

- `check-tools`: 7z OK, edzsplit OK (rc=0).
- `import`: 15.247 Downloads, 396.710 Uploads, 0 Errors;
  `upload_keys`: 389.941 tên phân biệt từ 396.710 dòng.
- `reconcile` với workbook nguồn: `ok=true`, 0 lệch trên cả 3 sheet.
- `export` (2 phút 47 giây) rồi `reconcile` lại bản export: `ok=true`, 0 lệch.
- `plan`: 14.827 unit = 14.775 pending + 52 skipped
  (49 `unsupported_kind` + 3 `oversized_set`); 7z nhiều phần: 22 chạy + 3 bỏ;
  7z đơn 281; EDZ 14.472.
- `preview`: unit đầu `row:1` = STT 1 `B&R Industrial Automation.7z`
  (183.315.398 bytes, Message ID 1753, chat `-1001188194766`), kế tiếp STT 2, 3, 4…
  đúng thứ tự Downloads.
- `status`: `max_stt` downloads 15.248; `scan_state` đã seed đúng con trỏ 3 chat
  (4054 / 14056 / 1993), `due=true` vì chưa quét lần nào.

### Chạy live thử (2026-12-19)

- 15:24–17:44, `run --live --limit 10` trên server production (production tạm dừng).
- `row:1` (`B&R Industrial Automation.7z`): **done** — 1.008 part đăng, 339 part
  trùng bỏ qua, 0 lỗi.
- `row:2` (`Bachmann Electronic.7z`): `retry_wait` — tải message 1945 bị Telegram
  timeout 6 lần (lỗi tạm thời, không ghi `Errors`).
- `Uploads` 396.710 → 397.718; `Errors` = 0; không có part kẹt `posting`.

### Chuyển giao Docker (2026-12-20)

- Image `oumijia/edz-lite:dev`; container `edz-lite` (`--restart unless-stopped`).
- Container production cũ `edz-v2-production` **dừng nhưng giữ lại** để rollback
  (`--restart=no`).
- Lần quét nguồn đầu tiên trong container: +20 dòng mới (đều `Khác`) → 14.847
  unit, 72 bỏ qua.
- Tồn đọng cần theo dõi: tốc độ (~2 giờ/unit ở send-delay 3 giây; đã giảm nhờ
  send-delay 0,5 giây và 4 bot đăng song song), rủi ro trùng với các bài
  production đăng sau snapshot workbook, chưa có guard dung lượng ổ đĩa.

### Ghi part trùng vào SQLite + 4 bot đăng song song (2026-12-20)

- `duplicate_parts`: thêm bảng nội bộ + backfill idempotent từ
  `output_parts.status='duplicate'` khi mở DB đọc-ghi. Trên DB thật đã tạo đủ
  **500 dòng** (`row:1`: 339, `row:2`: 161), 100% resolve được
  `matched_upload_stt` + `matched_message_id`; không ghi thêm gì vào `Uploads`
  (vẫn 397.718) hay `Errors` (vẫn 0), không thêm sheet XLSX. Lệnh
  `duplicates` và khóa `duplicate_parts` trong `status` hoạt động trên DB thật.
- Sender pool 4 bot: copy `publisher-v2-1..4.session` từ
  `/opt/oumijia/edz/data/` sang `/home/oumijia/edz-lite/data/senders/`
  (thư mục 700, file 600, chủ `1000:1000`, đối chiếu SHA-256); thêm
  `TG_SENDER_COUNT=4` + `TG_SENDER_<n>_SESSION/TOKEN` vào
  `/home/oumijia/edz-lite/edz-lite.env` (mode 600, backup
  `.bak-20261220`; `TG_API_ID/HASH` trùng `API_ID_1/HASH_1` của production).
- Test trên máy chủ: `123 passed, 8 skipped` (các file test edz_lite); toàn bộ
  repo 232 passed, chỉ còn 1 lỗi legacy có sẵn.
- Build: gắn tag rollback `oumijia/edz-lite:rollback-bffee15-20261220` cho
  image cũ, build lại `oumijia/edz-lite:dev`.
- Dừng container cũ lúc 02:43 UTC (không có part nào ở `posting`), chạy
  `check-senders` one-off: `ok=true` — reader (`omegaxz`) và cả 4 bot
  (`OUMIJIA_EDZ_01_bot`, `OUMIJIA_EDZ_03_bot`, `OUMIJIA_EDZ_02_bot`,
  `OUMIJIA_EDZ_Control_bot`) đều thấy kênh đích `Eplan EDZ Data Portal`,
  không gửi tin nào.
- Tạo lại container `edz-lite` (image mới, cùng mount/env, `--restart
  unless-stopped`): log `run start (parallel_posts=4 send_delay=0.5)`;
  `row:3` (`Balluff IEC+NFPA.7z`, 1.778.963.654 bytes ≈ 1,78 GB) tự nhận lại
  (attempt 2) lúc 02:44 UTC và đang tải lại từ đầu (~0,6 MB/giây, dự kiến
  khoảng 45 phút).

### Giải nén → tách → đăng xen kẽ theo từng origin (2026-12-20)

- Rà soát bản production cũ `edz-v2-production` (v23): lấy cách đăng ký từng
  output bền vững và để publisher chạy độc lập (không chờ hết 7z). `edz-lite`
  chuyển sang xử lý từng origin: giải nén đúng EDZ con (hoặc EDZ trực tiếp) →
  inspect/split (`edzsplit split --jobs 1`) → verify/ghi `output_parts` → đăng
  ngay khi số part `ready` đủ lấp đầy các làn gửi (hoặc sau origin cuối) → xóa
  file part đã đăng/trùng/lỗi và bản EDZ lồng trước khi sang EDZ kế tiếp.
  File nguồn trên cùng giữ đến khi unit kết thúc. `content_done=1` được ghi
  ngay sau origin cuối, trước lô đăng cuối, nên retry lỗi gửi không phải tải
  lại nguồn hay test lại 7z.
- Test mới: với 1 làn, thứ tự là extract → post → extract → post; retry sau
  FloodWait không giải nén lại origin đã xong và không sinh `Errors`.
- Test máy chủ: `134 passed, 1 skipped` (các file test `edz_lite`, có đặt
  `EDZ_LITE_7Z`/`EDZ_LITE_EDZSPLIT`); toàn repo `241 passed, 1 skipped`, chỉ
  còn 1 lỗi legacy có sẵn.
- Đã xem xét nhưng chưa đưa vào (ứng viên vòng sau, chi tiết ở Q17): tách
  từng part bằng `--from-file` để giảm thêm đỉnh đĩa trong một EDZ nhiều part;
  guard headroom đĩa trước khi giải nén; cooldown FloodWait lưu bền; đối soát
  đích fail-closed theo caption SHA-256 + kích thước; chính sách delay/rate
  theo lịch.
- Lưu ý: container đang chạy vẫn là image build lúc 02:43 UTC (có 4 làn song
  song, chưa có xử lý xen kẽ); `row:3` vẫn đang xử lý. Cần build lại image +
  tạo lại container sau khi `row:3` xong để dùng bản mới.

### Thông báo vận hành, điều khiển hai chiều, watchdog máy chủ (2026-12-20)

- `edz_lite/notify.py`: outbox nội bộ trong SQLite (bảng `notifications`,
  `SCHEMA_VERSION=2`) + gửi Bot API bằng thư viện chuẩn (text thuần, ≤3900 ký
  tự, che bí mật). Nguồn cảnh báo: pause/cần kiểm tra, hết lượt, lỗi bất ngờ,
  retry đến ngưỡng, gom `Errors` mới theo con trỏ, đĩa thấp/phục hồi, khởi
  động theo boot id, tổng kết định kỳ (lần đầu đặt mốc), crash khi `run`. Thử
  lại có backoff, lỗi 4xx vĩnh viễn đánh failed ngay, reset dòng `sending` kẹt,
  giãn tin info, `tick()` cô lập từng nguồn.
- `edz_lite/control.py`: `control-bot` hai chiều cho nhóm điều khiển “OUMIJIA
  EDZ Control” (`-1004306762566`, token fallback `EDZ_LITE_CONTROL_TOKEN` →
  token thông báo → Bot 4 → Bot 1): `/pause [lý do]`, `/resume`, `/scan`,
  `/status`, `/help`/`/start`. Xác minh admin/creator bằng `getChatMember`
  (fail closed, cache 60 giây) hoặc `EDZ_LITE_CONTROL_ADMIN_IDS`; chấp nhận
  admin ẩn danh; offset lưu ở meta; người không phải admin nhận tin từ chối;
  bỏ qua chat khác, bot khác và lệnh gửi cho bot khác.
- Móc nối pipeline: `PipelineConfig.pause_check` kiểm tra lúc bắt đầu `run` và
  ở mỗi ranh giới unit; dừng với `operator_pause` hoặc `scan_due` chỉ sau khi
  unit hiện tại chạy xong; lỗi bị bỏ qua; `/resume` không bao giờ bỏ pause của
  unit do lỗi.
- Entrypoint: khởi tạo schema cộng thêm, chạy nền `notify-daemon` +
  `control-bot`, thông báo khởi động, vòng nghỉ khi `control.paused=1`, quét
  ngay khi `/scan` đặt `control.scan_pending=1`.
- CLI: `notifications`, `notify-test --confirm`, `notify-startup`,
  `notify-summary`, `notify-dispatch`, `notify-daemon`, `control-bot`; `status`
  thêm `notifications`, `control`, `recent_notifications`; `check-senders` thêm
  preflight thông báo (`getMe`/`getChat`/`getChatMember` cảnh báo quyền admin,
  không gửi tin).
- Watchdog máy chủ `scripts/edz-lite-watchdog.py` (chỉ stdlib) + template
  `scripts/systemd/edz-lite-watchdog.service` và `.timer` (mỗi 60 giây):
  container dừng/OOM (nhắc mỗi ngày), RestartCount/StartedAt/container ID thay
  đổi, mất container, đĩa dưới ngưỡng (mặc định 20 GB, nhắc mỗi ngày), phục
  hồi. State JSON + outbox thử lại ở
  `/home/oumijia/edz-lite/watchdog-state.json`; `--dry-run` không ghi, không
  gửi.
- Test: mới `tests/test_notify.py`, `tests/test_control.py`,
  `tests/test_watchdog.py`; bổ sung `test_db_schema.py` (schema v2 + bảng
  outbox), `test_cli.py` (lệnh/status mới), `test_processor.py`
  (`pause_check` đầu run/giữa unit, lỗi bị bỏ qua).
- Test máy chủ: `178 passed, 1 skipped` (các file `edz_lite`); toàn repo
  `287 passed, 1 skipped`, chỉ còn 1 lỗi legacy có sẵn. Test local (không có
  binary công cụ): `171 passed, 8 skipped`.
- Chưa triển khai: container đang chạy vẫn là image 02:43 UTC; các khóa
  `EDZ_LITE_NOTIFY_*` / `EDZ_LITE_CONTROL_*` chưa có trong
  `/home/oumijia/edz-lite/edz-lite.env`; timer watchdog chưa cài. Triển khai
  sau khi `row:3` xong (xem bước tiếp theo).

### API kho EDZ cho Tool Oumijia (2026-12-20)

- `edz_lite/library.py`: API HTTP riêng chỉ loopback có bearer token, do
  `run` phục vụ (tìm trên bảng công khai `Uploads`, job tải từ kênh đích
  qua session reader, phục vụ nội dung hỗ trợ HTTP Range, SHA-256 tính ở
  lần tải đã xác minh đầu tiên và được cache).
- Bảng nội bộ `library_jobs` / `library_hashes` (`SCHEMA_VERSION=3`); ba
  bảng công khai, bản xuất XLSX và lịch sử dòng không bị thay đổi.
- Định danh artifact là `u<Uploads.STT>` vì Telegram không lưu hash nội
  dung; client Windows trong Tool Oumijia được sửa để gửi `artifact_id`
  và kiểm tra lại dung lượng + SHA-256 do server tính.
- Test: `tests/test_library.py` (7 test mới) cùng bộ test cũ; test tích hợp
  chéo ngôn ngữ trên Windows (client C# thật gọi API này với transport giả)
  đạt 12/12 mục.
- Đã commit và push `e281c75` trên `feat/sqlite-control-pipeline`.
- Add-in Tool Oumijia build với API EPLAN 2022 (0 cảnh báo / 0 lỗi),
  `EdzUiSmoke` đạt, add-in đã cài trên máy EPLAN Electric P8 2022.0.3 và
  `OumijiaSelfTest` đạt.

### Triển khai production: thông báo, điều khiển và API kho EDZ (2026-12-20)

- Container được tạo lại lúc 06:08 UTC từ `oumijia/edz-lite:dev` build trên
  nhánh này (build lại lúc 06:17 với bản sửa FloodWait/retry-wait), publish
  `127.0.0.1:19475` cho API kho EDZ; image cũ vẫn giữ tag
  `oumijia/edz-lite:rollback-8744230-20261220`.
- Cảnh báo khởi động/thử lại đã gửi vào nhóm điều khiển (`notify-test
  --confirm` tin 5154), control bot đang poll, `edz-lite-watchdog.timer` đã bật
  và dry-run sạch.
- Kiểm tra Kho EDZ thật qua SSH tunnel: health, tìm kiếm, tải có xác minh
  `BAL.BCC0CPR.edz` (117.395 byte; SHA-256 do server tính được kiểm lại trên
  Windows), hash được cache và hiển thị sau đó.
- `row:3` tiếp tục giữa unit và đăng xen kẽ: 4 làn bận, 124 part đã đăng lúc
  06:18 UTC, 0 lỗi.

### Kiểm tra máy chủ sau phiên chạy đêm (2026-12-21)

- Máy chủ truy cập qua cầu stunnel sẵn có `127.0.0.1:2222` (địa chỉ LAN
  `192.168.1.4` không tới được từ máy Wi-Fi); container `edz-lite` chạy 21 giờ,
  0 lần restart, 0 OOM, còn 204 GB trống.
- `row:3` xong: 3.534 đăng + 634 trùng (4.168 part), 40 lần thử (FloodWait;
  D20 giữ unit chạy). `row:4`-`row:8` xong; `row:9` đang chạy (22.742 origin,
  gần như toàn trùng). `Uploads` 405.603, `Errors` 0.
- `%APPDATA%\Tool Oumijia\tunnel\start-tunnel.cmd` đổi sang
  `-host=127.0.0.1 -port=2222` (stunnel); kiểm tra Kho EDZ thật lại đạt
  end-to-end (health, tìm kiếm, tải có xác minh `BAL.BCC0CPR.edz`, SHA-256
  cache hiển thị).
- Sửa spam cảnh báo thử lại (D21): 37 tin cho `row:3` -> một tin mỗi unit mỗi
  giờ (`EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S`, mặc định 3600 giây).
- Watchdog timer đang bật; control bot vẫn poll dù Bot API Telegram chập chờn
  (reset kết nối).

### Tăng tốc giải nén 7z solid cho `row:24` (`Festo.7z`) (2026-12-29)

- Nguyên nhân: `Festo.7z` là 7z solid một khối LZMA2 với 47.297 EDZ; đường D17
  chạy `7z x -so` cho từng member nên mỗi lần đều giải nén lại khối từ đầu
  (O(N²)). Đến 29/12, `row:24` mới xong 35,7k origin sau gần 6 ngày; tốc độ
  tụt còn ~144 part/giờ dù 4 làn gửi đang rảnh.
- D22 (commit `6c2290d`): nhận diện `Solid = +`, giải nén theo lô vào
  `work/solid` (tối đa 4 GiB / 20.000 member / 1 MiB argv, chừa 5 GiB đĩa),
  rồi xử lý/đăng từng EDZ như cũ; lỗi lô không phải hạ tầng ghi
  `solid.batch_fallback` và quay về giải nén từng member.
- Bổ sung (commit `9a729a2`): khi FloodWait làm unit thử lại, giữ thư mục lô
  và chỉ giải nén member còn thiếu; cache kết quả `7z t` của archive nguồn
  theo kích thước + mtime. Lần thử lại ghi `solid.batch_reused`, không giải
  nén lại ~0,8 GB mỗi chu kỳ.
- Kiểm thử: local 69 passed, 9 skipped (Windows không có 7z/edzsplit);
  server 314 passed, 1 skipped (chỉ còn lỗi có sẵn thiếu fixture `contracts/`).
- Triển khai 03:40:38 UTC (10:40:38 VN) từ `oumijia/edz-lite:dev`; image cũ
  giữ tag `oumijia/edz-lite:rollback-6c2290d-20261229` (và
  `rollback-82ad1e3-20261229`).
- Kết quả đo 03:42–03:45 UTC: lần giải nén lô 11.065 EDZ (820 MB) mất ~75 giây
  gồm `7z t` + `7z x`; sau đó mỗi chu kỳ FloodWait chỉ đăng ~80 part trong
  ~22 giây rồi chờ ~35–39 giây, ghi `solid.batch_reused`; tốc độ ổn định
  ~4.700 part/giờ (trước đây 144 part/giờ). `Uploads` 448.124, `Errors` 0,
  `quick_check` ok, container không restart/OOM, còn 202 GB đĩa (work 2,4 GB).
- Dự kiến `row:24` còn ~10,8k origin, xong sau ~2,3 giờ (khoảng 13:00 VN).

## Lỗi có sẵn, không liên quan

- `tests/test_snapshot_watermark_golden.py` (legacy) fail vì thiếu
  `contracts/snapshot_watermark_v1_golden.json`; thư mục `contracts/` chưa từng
  được commit vào repo (0 file tracked) và cũng không có trong bản production.
  Không sửa vì nằm ngoài phạm vi công việc này.

## Đang chờ / bước tiếp theo

1. Theo dõi `row:24` chạy hết (dự kiến ~13:00 VN 29/12): xác nhận tốc độ,
   không có part kẹt `posting`, không sinh `Errors`, `Uploads`/`duplicate_parts`
   tăng đúng; sau đó tiếp tục hàng đợi còn lại (14.752 unit chờ).
2. UAT giao diện Tool Oumijia trong EPLAN với chủ dự án (Kho EDZ: tìm,
   Tải EDZ, Tải & nhập EPLAN trên Parts Database thử nghiệm) và smoke test
   nhóm điều khiển (`/status`, `/pause`, `/resume`, `/scan`).
3. Xuất workbook cập nhật sau khi sao lưu bản gốc; giữ `edz-v2-production`
   dừng để rollback đến khi chủ dự án xác nhận.
4. Cân nhắc xoay vòng sudo password đã từng trao đổi trong chat.
