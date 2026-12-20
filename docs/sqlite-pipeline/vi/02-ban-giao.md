# 02 — Bàn giao vận hành

## 1. Thành phần

- `edz_lite/` — gói pipeline (CLI `python -m edz_lite`).
- `tests/` — bộ test của `edz_lite` (tên file có tiền tố riêng, không đụng bộ
  test legacy `edzbot`).
- `edzbot/` — mã legacy, **không sửa đổi** trong công việc này.

## 2. Cài đặt môi trường

Yêu cầu: Python 3.12+, SQLite 3.45+, `7z` (p7zip), `edzsplit`, `openpyxl`,
`pytest`, và `telethon` chỉ khi chạy live.

Trên máy chủ hiện tại:

```bash
cd /home/oumijia/edz-lite/repo
/home/oumijia/edz-lite/venv/bin/python -m pip install -r requirements.txt
/home/oumijia/edz-lite/venv/bin/python -m pip install openpyxl pytest
```

Binary công cụ:

```bash
export EDZ_LITE_7Z=/home/oumijia/edz-lite/vendor/p7zip/7z
export EDZ_LITE_EDZSPLIT=/home/oumijia/edz-lite/bin/edzsplit
```

## 3. Biến môi trường

| Biến | Ý nghĩa |
| --- | --- |
| `EDZ_LITE_DB` | Đường dẫn SQLite mặc định (thay cho `--db`) |
| `EDZ_LITE_DATA` | Thư mục dữ liệu mặc định (thay cho `--data-dir`) |
| `EDZ_LITE_7Z` | Đường dẫn `7z` |
| `EDZ_LITE_EDZSPLIT` | Đường dẫn `edzsplit` |
| `EDZ_LITE_SEND_DELAY` | Nghỉ giữa các lần gửi trên mỗi làn (mặc định entrypoint: 0.5 giây) |
| `EDZ_LITE_PARALLEL_POSTS` | Số làn đăng song song trong unit (mặc định 4, bị chặn bởi số sender) |
| `EDZ_LITE_SLEEP_IDLE` / `EDZ_LITE_SLEEP_ERROR` | Giây nghỉ của entrypoint khi hết việc / khi lỗi hoặc có unit `paused` |
| `TG_API_ID` / `TG_API_HASH` | Thông tin Telethon cho reader (chỉ live, không bao giờ in ra) |
| `TG_SESSION` | Session Telethon user riêng cho reader (tải, quét, tra cứu kênh đích) |
| `TG_SENDER_COUNT` | Số bot gửi (0 hoặc bỏ trống = đăng tuần tự bằng reader như cũ) |
| `TG_SENDER_<n>_SESSION` | Đường dẫn session của bot gửi thứ `n` (ví dụ `/data/senders/publisher-v2-1.session`) |
| `TG_SENDER_<n>_TOKEN` | Bot token của bot gửi thứ `n` (lấy từ `bot.start(bot_token=...)`) |
| `TG_SENDER_API_ID` / `TG_SENDER_API_HASH` | Tùy chọn: API ID/hash riêng cho bot gửi; thiếu thì dùng `TG_API_ID`/`TG_API_HASH` |

Không đặt bí mật trong file repo, log hay SQLite. Reader luôn dùng session
riêng; ngoại lệ duy nhất được chủ dự án phê duyệt là dùng lại 4 bot publisher
production làm sender pool (chỉ gửi, không tải/quét).

## 4. Lệnh CLI

```text
python -m edz_lite import --xlsx <file> --db <sqlite>            # chỉ tạo DB mới
python -m edz_lite export --db <sqlite> --out <xlsx> [--overwrite]
python -m edz_lite reconcile --db <sqlite> --xlsx <file>          # rc=1 nếu lệch
python -m edz_lite plan --db <sqlite>
python -m edz_lite preview --db <sqlite> [--limit N]
python -m edz_lite status --db <sqlite>
python -m edz_lite duplicates --db <sqlite> [--unit UNIT_KEY] [--limit N]
python -m edz_lite check-tools [--sevenzip P] [--edzsplit P]
python -m edz_lite check-senders                                 # kiểm tra reader + bot + kênh đích, không gửi
python -m edz_lite scan --db <sqlite> (--preview | --live) [--data-dir D]
python -m edz_lite run --db <sqlite> --data-dir D --live [--limit N]
                   [--retry-paused] [--max-attempts N]
                   [--backoff-base S] [--backoff-max S] [--send-delay S]
                   [--parallel-posts N]
                   [--caption-template T] [--sevenzip P] [--edzsplit P]
python -m edz_lite resolve-part --db <sqlite> --data-dir D \
                   --part-id N --action (posted|retry) [--message-id M]
python -m edz_lite login-live --session <path> --confirm [--overwrite]
```

Mọi lệnh đều in JSON ra stdout để dễ ghi log và đối soát.

## 5. Cấu trúc SQLite

Bảng công khai (xuất ra XLSX, đúng thứ tự cột của workbook gốc):

- `downloads` (khóa chính `(chat_id, message_id)`, `stt` UNIQUE)
- `uploads` (khóa chính `stt`; `(chat_id, message_id)` UNIQUE)
- `errors` (khóa chính `stt`)

Bảng nội bộ: `meta`, `upload_keys`, `duplicate_parts`, `units`, `unit_members`,
`origin_items`, `output_parts`, `error_links`, `scan_state`, `events`.

- `duplicate_parts(id, unit_key, part_name, part_name_norm, source_file,
  size_bytes, matched_upload_stt, matched_message_id, detected_at)` — nhật ký
  mọi part bị bỏ qua vì trùng tên đã có trong `Uploads`; UNIQUE
  `(unit_key, part_name_norm)`. Bảng chỉ để đối soát, **không** xuất ra XLSX và
  **không** ghi vào `Uploads`. Các part trùng cũ
  (`output_parts.status='duplicate'`) được tự động backfill idempotent khi mở
  DB ở chế độ đọc-ghi. Xem bằng `python -m edz_lite duplicates`.
- `status` trả thêm khóa `duplicate_parts` (tổng số dòng; trả 0 với DB cũ chưa
  có bảng).

Ghi luôn nằm trong `BEGIN IMMEDIATE`; DB dùng WAL + `synchronous=FULL`.

## 6. Quy trình vận hành

### 6.1 Nạp dữ liệu lần đầu (Pha 0/1)

```bash
export EDZ_LITE_7Z=/home/oumijia/edz-lite/vendor/p7zip/7z
export EDZ_LITE_EDZSPLIT=/home/oumijia/edz-lite/bin/edzsplit
DB=/home/oumijia/edz-lite/data/control.sqlite3
SRC=/home/oumijia/edz-lite/data/SQ_Lite_EDZ_2026-12-19.xlsx

python -m edz_lite check-tools
python -m edz_lite import --xlsx "$SRC" --db "$DB"
python -m edz_lite reconcile --db "$DB" --xlsx "$SRC"     # phải ok=true
python -m edz_lite export --db "$DB" --out /tmp/roundtrip.xlsx
python -m edz_lite reconcile --db "$DB" --xlsx /tmp/roundtrip.xlsx
```

`import` từ chối ghi đè DB đã có dữ liệu. Muốn nạp lại: sao lưu rồi xóa thủ công.

### 6.2 Lập kế hoạch và xem trước (Pha 2)

```bash
python -m edz_lite plan --db "$DB"
python -m edz_lite preview --db "$DB" --limit 10
python -m edz_lite status --db "$DB"
```

Kỳ vọng: 14.827 unit; 14.775 chờ xử lý; 49 `Khác` + 3 bộ quá lớn bị bỏ qua;
unit đầu tiên là STT 1 `B&R Industrial Automation.7z`.

### 6.3 Chạy thật (Pha 3, chỉ sau phê duyệt)

Điều kiện bắt buộc:

1. Đã review dry-run và được chủ dự án phê duyệt.
2. Reader dùng session Telethon **riêng**, đăng nhập bằng `login-live` (không
   dùng session user production). 4 bot publisher production được phép dùng lại
   làm sender pool (chỉ gửi) nếu đã cấu hình `TG_SENDER_*`.
3. Đã chạy `python -m edz_lite check-senders` và nhận `ok=true` (reader, mọi
   bot gửi và kênh đích đều nhìn thấy nhau; lệnh không gửi tin nào).
4. Đã xác nhận caption (mặc định `{file_name}`).

Chạy giới hạn trước:

```bash
python -m edz_lite run --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --live --limit 10 --parallel-posts 4
python -m edz_lite status --db "$DB"
```

Sau đó tăng dần giới hạn. Dừng khi `stop_reason` là `retry_wait`, `unit_paused`
hay `paused`; xử lý theo mục 7.

### 6.4 Xuất báo cáo

```bash
python -m edz_lite export --db "$DB" --out <workbook.xlsx> --overwrite
```

Luôn sao lưu workbook đích trước khi ghi đè.

### 6.5 Chạy bằng Docker trên production

Image được đóng gói từ `Dockerfile.edz-lite` (không chứa bí mật hay binary công cụ):

```bash
cd /home/oumijia/edz-lite/repo
docker build -f Dockerfile.edz-lite -t oumijia/edz-lite:dev .
```

File môi trường runtime (quyền 600, nằm ngoài repo):
`/home/oumijia/edz-lite/edz-lite.env`

```text
TG_API_ID=...
TG_API_HASH=...
TG_SESSION=/data/pipeline.session
TG_SENDER_COUNT=4
TG_SENDER_1_SESSION=/data/senders/publisher-v2-1.session
TG_SENDER_1_TOKEN=...
TG_SENDER_2_SESSION=/data/senders/publisher-v2-2.session
TG_SENDER_2_TOKEN=...
TG_SENDER_3_SESSION=/data/senders/publisher-v2-3.session
TG_SENDER_3_TOKEN=...
TG_SENDER_4_SESSION=/data/senders/publisher-v2-4.session
TG_SENDER_4_TOKEN=...
EDZ_LITE_DB=/data/control.sqlite3
EDZ_LITE_DATA=/data
EDZ_LITE_7Z=/tools/p7zip/7z
EDZ_LITE_EDZSPLIT=/tools/bin/edzsplit
EDZ_LITE_SEND_DELAY=0.5
EDZ_LITE_PARALLEL_POSTS=4
```

Bốn file session bot đặt trong `/home/oumijia/edz-lite/data/senders/` (thư mục
quyền 700, file quyền 600, chủ `1000:1000`, mount vào `/data/senders`). Không
copy session/token vào repo hay image.

Chạy container:

```bash
docker run -d --name edz-lite --restart unless-stopped \
  --env-file /home/oumijia/edz-lite/edz-lite.env \
  --user "$(id -u):$(id -g)" \
  -v /home/oumijia/edz-lite/data:/data \
  -v /home/oumijia/edz-lite/bin:/tools/bin:ro \
  -v /home/oumijia/edz-lite/vendor/p7zip:/tools/p7zip:ro \
  oumijia/edz-lite:dev
```

Kiểm tra reader + 4 bot + kênh đích trước khi chạy (container one-off, không
gửi tin):

```bash
docker run --rm --user 1000:1000 \
  --env-file /home/oumijia/edz-lite/edz-lite.env \
  -v /home/oumijia/edz-lite/data:/data \
  --entrypoint python oumijia/edz-lite:dev -m edz_lite check-senders
```

Entrypoint (`scripts/edz-lite-entrypoint.sh`) lặp: quét nguồn khi đến hạn
(hàng tháng) → `run --live --send-delay "$EDZ_LITE_SEND_DELAY"
--parallel-posts "$EDZ_LITE_PARALLEL_POSTS"` → nghỉ. Unit `paused` làm vòng lặp
backoff. Trước khi build image mới, gắn tag rollback cho image đang chạy
(ví dụ `oumijia/edz-lite:rollback-<commit>-<ngày>`) để có thể tạo lại container
cũ khi cần.

Chuyển giao: dừng container cũ nhưng **giữ lại** để rollback.

```bash
docker stop edz-v2-production
docker update --restart=no edz-v2-production
# rollback:
docker update --restart=unless-stopped edz-v2-production && docker start edz-v2-production
docker stop edz-lite
```

Không chạy hai pipeline cùng lúc: cả hai đăng lên cùng kênh đích.

## 7. Sự cố và phục hồi

| `stop_reason` | Ý nghĩa | Hành động |
| --- | --- | --- |
| `queue_empty` | Hết việc | Không cần làm gì |
| `limit_reached` | Đủ giới hạn `--limit` | Chạy tiếp nếu muốn |
| `retry_wait` | Unit đang chờ backoff | Chạy lại sau `next_attempt_at` |
| `paused` | Hết `max_attempts` hoặc lỗi bất ngờ | Xem `last_error`; `run --retry-paused` |
| `unit_paused` | Unit paused chặn hàng đợi | Như trên |

Khi đăng song song 4 làn, nếu một part gặp lỗi tạm thời (FloodWait, timeout,
mạng): luồng chính ngừng nạp part mới, chờ các lời gọi đang bay hoàn tất và
ghi nhận kết quả, đưa riêng part bị lỗi tạm thời sạch về `ready` rồi mới pause
unit. Part gửi mơ hồ được tra tên trên kênh đích trước; không thấy thì giữ
`posting` và chờ `resolve-part` như dưới đây. Kiểm tra nhanh số part đang
`posting`/`ready` và các part trùng đã ghi nhận:

```bash
python -m edz_lite status --db "$DB"
python -m edz_lite duplicates --db "$DB" --unit "<unit_key>" --limit 20
```

### Part ở trạng thái `posting`

Khi gửi mơ hồ và không thấy tên file trên kênh đích, pipeline dừng và chờ.
Người vận hành kiểm tra kênh đích, sau đó:

```bash
# Tin nhắn đã thực sự có trên kênh đích (điền message id):
python -m edz_lite resolve-part --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --part-id <id> --action posted --message-id <id_tin_nhan>

# Đã chắc chắn không có trên kênh đích:
python -m edz_lite resolve-part --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --part-id <id> --action retry
```

## 8. Những điều tuyệt đối không làm

- Không sửa/xóa `/data/state-v2.sqlite3` hay service production.
- Không xóa tin nhắn Telegram.
- Không commit `.env`, session, token, DB, EDZ/7z mẫu, log.
- Không chạy live khi chưa phê duyệt; reader không dùng session user
  production; bot production chỉ được dùng để gửi đúng như Q11.
- Không ghi part trùng vào `Uploads` hay thêm sheet XLSX; chỉ dùng
  `duplicate_parts`.
- Không sửa tay `Downloads` cũ trong DB (chỉ nối thêm qua scan).
