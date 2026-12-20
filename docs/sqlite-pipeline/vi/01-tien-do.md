# 01 — Tiến độ

Cập nhật: 2026-12-19 (giờ máy chủ).

Draft PR: [#16](https://github.com/wuwenhou/oumijia-edz-python/pull/16)
(nhánh `feat/sqlite-control-pipeline`, chỉ merge sau khi chủ dự án phê duyệt).

## Trạng thái tổng quan

| Hạng mục | Trạng thái |
| --- | --- |
| Mã nguồn `edz_lite` | Hoàn tất, đã chạy được trên máy chủ |
| Bộ test `edz_lite` | 107 passed, 1 skipped (test workbook thật có gate; đã chạy riêng: 8/8 passed) |
| Test legacy `edzbot` | Không hồi quy; 1 lỗi có sẵn (xem bên dưới) |
| Pha 0: import / reconcile / export / plan / preview / status | Hoàn tất trên dữ liệu thật |
| Chạy live Telegram | Đã chạy thử `row:1` (1.008 part đăng); container `edz-lite` đang chạy trên production |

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
  `transport`, `telethon_transport`, `scanner`, `processor`, `cli`, `__main__`.
- Test: `test_names`, `test_db_schema`, `test_excel_roundtrip`, `test_planner`,
  `test_processor`, `test_scanner`, `test_tools`, `test_tools_integration`,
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
- Tồn đọng cần theo dõi: tốc độ (~2 giờ/unit ở send-delay 3 giây; container dùng
  0,5 giây), rủi ro trùng với các bài production đăng sau snapshot workbook,
  chưa có guard dung lượng ổ đĩa.

## Lỗi có sẵn, không liên quan

- `tests/test_snapshot_watermark_golden.py` (legacy) fail vì thiếu
  `contracts/snapshot_watermark_v1_golden.json`; thư mục `contracts/` chưa từng
  được commit vào repo (0 file tracked) và cũng không có trong bản production.
  Không sửa vì nằm ngoài phạm vi công việc này.

## Đang chờ / bước tiếp theo

1. Rà soát kết quả khô và chấp nhận kế hoạch.
2. Chủ dự án phê duyệt chạy live + xác nhận caption (mặc định `{file_name}`).
3. Tạo session Telethon **riêng** (`login-live`) bằng `TG_API_ID`/`TG_API_HASH`.
4. `run --live --limit 10`, kiểm tra, rồi tăng dần; xuất workbook cập nhật sau
   khi sao lưu bản gốc.
