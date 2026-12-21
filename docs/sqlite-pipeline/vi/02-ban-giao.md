# 02 — Bàn giao vận hành

## 1. Thành phần

- `edz_lite/` — gói pipeline (CLI `python -m edz_lite`), gồm `notify.py`
  (outbox cảnh báo + gửi Bot API) và `control.py` (hai chiều `/pause`
  `/resume` `/scan` `/status`).
- `scripts/edz-lite-watchdog.py` + `scripts/systemd/edz-lite-watchdog.service`
  và `.timer` — watchdog host (chỉ stdlib) theo dõi container và đĩa trống.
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
| `EDZ_LITE_SLEEP_OPERATOR_PAUSE` | Giây nghỉ của entrypoint khi đang `/pause` (mặc định 5) |
| `EDZ_LITE_NOTIFY_INTERVAL` | Chu kỳ poll của `notify-daemon` (mặc định 15 giây) |
| `EDZ_LITE_NOTIFY_ENABLED` | Bật cảnh báo vận hành (mặc định true) |
| `EDZ_LITE_NOTIFY_CHAT_ID` | Chat nhận cảnh báo (mặc định `-1004306762566`, nhóm “OUMIJIA EDZ Control”) |
| `EDZ_LITE_NOTIFY_TOKEN` | Token bot gửi cảnh báo; thiếu thì dùng `TG_SENDER_4_TOKEN`, rồi `TG_SENDER_1_TOKEN` |
| `EDZ_LITE_NOTIFY_SUMMARY_HOURS` | Chu kỳ tổng kết (giờ, mặc định 12) |
| `EDZ_LITE_NOTIFY_RETRY_THRESHOLD` | Cảnh báo `unit.retry_wait` từ lần thử này (mặc định 3) |
| `EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S` | Số giây tối thiểu giữa hai cảnh báo thử lại của cùng một unit (mặc định 3600) |
| `EDZ_LITE_NOTIFY_DISK_MIN_GB` | Ngưỡng cảnh báo đĩa thấp (GB, mặc định 20) |
| `EDZ_LITE_NOTIFY_DISK_PATH` | Đường dẫn kiểm tra dung lượng (mặc định `EDZ_LITE_DATA`) |
| `EDZ_LITE_NOTIFY_MIN_INTERVAL` | Khoảng cách tối thiểu giữa tin info (giây, mặc định 300) |
| `EDZ_LITE_NOTIFY_MAX_PER_RUN` | Tối đa thông báo gửi mỗi lượt dispatch (mặc định 10) |
| `EDZ_LITE_NOTIFY_BACKLOG` | `1` = cảnh báo cả `Errors` cũ lần đầu (mặc định 0 = chỉ đặt con trỏ) |
| `EDZ_LITE_NOTIFY_MAX_ATTEMPTS` | Số lần thử gửi tối đa trước khi đánh failed (mặc định 5) |
| `EDZ_LITE_CONTROL_ENABLED` | Bật bot điều khiển hai chiều (mặc định true) |
| `EDZ_LITE_CONTROL_CHAT_ID` | Chat điều khiển (fallback: chat thông báo; mặc định `-1004306762566`) |
| `EDZ_LITE_CONTROL_TOKEN` | Token bot điều khiển (fallback: token thông báo, `TG_SENDER_4_TOKEN`, `TG_SENDER_1_TOKEN`) |
| `EDZ_LITE_CONTROL_ADMIN_IDS` | Tùy chọn: danh sách user ID admin bổ sung, cách nhau bằng dấu phẩy; admin/creator nhóm được xác minh bằng `getChatMember` |
| `EDZ_LITE_CONTROL_POLL_TIMEOUT` | Timeout long-poll Bot API (giây, mặc định 25) |
| `EDZ_LITE_LIBRARY_ENABLED` | Bật API kho EDZ riêng do `run` phục vụ (mặc định true) |
| `EDZ_LITE_LIBRARY_TOKEN` | Bearer token cho Tool Oumijia (≥32 ký tự, không bao giờ in ra; bỏ trống = tắt API) |
| `EDZ_LITE_LIBRARY_HOST` / `EDZ_LITE_LIBRARY_PORT` | Địa chỉ/cổng bind loopback (mặc định `127.0.0.1:19475`; từ chối địa chỉ không loopback) |
| `EDZ_LITE_LIBRARY_MAX_DOWNLOADS` | Số lượt tải Telegram song song cho job thư viện (mặc định 2, khoảng 1-4) |
| `EDZ_LITE_LIBRARY_JOB_HOURS` | Thời gian giữ cache file đã xác minh (mặc định 24 giờ) |
| `EDZ_LITE_LIBRARY_DISK_RESERVE_GB` | Dung lượng trống giữ lại khi tải file thư viện (mặc định 5 GB) |
| `EDZ_LITE_LIBRARY_ALLOW_NON_LOOPBACK` | `1` cho phép bind `0.0.0.0` trong container chỉ publish cổng ra loopback của host (mặc định 0) |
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
python -m edz_lite check-senders                                 # kiểm tra reader + bot + kênh đích + preflight thông báo, không gửi
python -m edz_lite notifications --db <sqlite> [--state S] [--limit N]
python -m edz_lite notify-test --confirm                         # gửi tin thử thật vào nhóm điều khiển
python -m edz_lite notify-startup --db <sqlite> [--boot-id ID]
python -m edz_lite notify-summary --db <sqlite> [--scheduled]
python -m edz_lite notify-dispatch --db <sqlite> [--limit N]
python -m edz_lite notify-daemon --db <sqlite> [--interval S] [--once]
python -m edz_lite control-bot --db <sqlite> [--once]
python -m edz_lite scan --db <sqlite> (--preview | --live) [--data-dir D]
python -m edz_lite run --db <sqlite> --data-dir D --live [--limit N]
                   [--retry-paused] [--max-attempts N]
                   [--backoff-base S] [--backoff-max S] [--send-delay S]
                   [--parallel-posts N]
                   [--caption-template T] [--sevenzip P] [--edzsplit P]
                   [--retry-wait-max S]   # vẫn phục vụ qua các lần chờ ngắn
                   # phục vụ API kho EDZ (Tool Oumijia) trong lúc chạy
                   # khi có EDZ_LITE_LIBRARY_TOKEN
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
`origin_items`, `output_parts`, `error_links`, `scan_state`, `events`,
`notifications`, `library_jobs`, `library_hashes`.

- `notifications(id, event_key UNIQUE, category, severity, unit_key, subject,
  body, state, attempts, next_attempt_at, last_error, created_at, updated_at,
  sent_at, sent_message_id)` — outbox cảnh báo nội bộ (schema phiên bản 2).
  `state` là `pending/sending/sent/failed`; không bao giờ xuất XLSX, không
  thuộc `downloads`/`uploads`/`errors`. Xem bằng `python -m edz_lite
  notifications` hoặc khóa `notifications` trong `status`.

- `duplicate_parts(id, unit_key, part_name, part_name_norm, source_file,
  size_bytes, matched_upload_stt, matched_message_id, detected_at)` — nhật ký
  mọi part bị bỏ qua vì trùng tên đã có trong `Uploads`; UNIQUE
  `(unit_key, part_name_norm)`. Bảng chỉ để đối soát, **không** xuất ra XLSX và
  **không** ghi vào `Uploads`. Các part trùng cũ
  (`output_parts.status='duplicate'`) được tự động backfill idempotent khi mở
  DB ở chế độ đọc-ghi. Xem bằng `python -m edz_lite duplicates`.
- `status` trả thêm khóa `duplicate_parts` (tổng số dòng; trả 0 với DB cũ chưa
  có bảng).
- `library_jobs(job_id TEXT PK, upload_stt, status, bytes_done, file_name,
  size_bytes, sha256, file_path, error, created_at, updated_at, expires_at)` —
  job tải EDZ cho Tool Oumijia. `status` là
  `queued/downloading/ready/failed/cancelled`; file đã xác minh được cache
  `EDZ_LITE_LIBRARY_JOB_HOURS`. Chỉ nội bộ, không xuất XLSX.
- `library_hashes(upload_stt PK, sha256, size_bytes, computed_at)` — cache
  SHA-256 cho dòng `Uploads`. Telegram không lưu hash nội dung nên hash được
  tính ở lần tải đã xác minh đầu tiên (và điền sẵn từ `output_parts` khi part
  do pipeline này đăng). `status` báo trạng thái job thư viện + số hash đã
  cache trong khóa `library`.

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
EDZ_LITE_SLEEP_OPERATOR_PAUSE=5
EDZ_LITE_NOTIFY_INTERVAL=15
# Cảnh báo + điều khiển hai chiều (mặc định dùng token Bot 4 và nhóm điều khiển)
EDZ_LITE_NOTIFY_ENABLED=true
EDZ_LITE_NOTIFY_CHAT_ID=-1004306762566
EDZ_LITE_NOTIFY_TOKEN=
EDZ_LITE_NOTIFY_SUMMARY_HOURS=12
EDZ_LITE_NOTIFY_RETRY_THRESHOLD=3
EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S=3600
EDZ_LITE_NOTIFY_DISK_MIN_GB=20
EDZ_LITE_NOTIFY_MIN_INTERVAL=300
EDZ_LITE_NOTIFY_MAX_PER_RUN=10
EDZ_LITE_NOTIFY_BACKLOG=0
EDZ_LITE_NOTIFY_MAX_ATTEMPTS=5
EDZ_LITE_NOTIFY_DISK_PATH=/data
EDZ_LITE_CONTROL_ENABLED=true
EDZ_LITE_CONTROL_CHAT_ID=-1004306762566
EDZ_LITE_CONTROL_TOKEN=
EDZ_LITE_CONTROL_ADMIN_IDS=
EDZ_LITE_CONTROL_POLL_TIMEOUT=25
```

Để trống `EDZ_LITE_NOTIFY_TOKEN` / `EDZ_LITE_CONTROL_TOKEN` sẽ dùng lại
`TG_SENDER_4_TOKEN` (rồi `TG_SENDER_1_TOKEN`). `.env.example` có cùng khối
edz_lite với bí mật để trống.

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

Entrypoint (`scripts/edz-lite-entrypoint.sh`) mở DB một lần (nâng schema cộng
thêm lên phiên bản 2), chạy nền `notify-daemon` và `control-bot`, xếp thông
báo khởi động, rồi lặp: nghỉ khi `control.paused=1` → quét nguồn khi đến hạn
(hàng tháng, hoặc ngay khi `/scan` đặt `control.scan_pending=1`) → `run --live
--send-delay "$EDZ_LITE_SEND_DELAY" --parallel-posts
"$EDZ_LITE_PARALLEL_POSTS"` → nghỉ. Unit `paused` làm vòng lặp backoff. Lỗi
của helper/thông báo được ghi log và không bao giờ làm dừng vòng lặp. Trước
khi build image mới, gắn tag rollback cho image đang chạy (ví dụ
`oumijia/edz-lite:rollback-<commit>-<ngày>`) để có thể tạo lại container cũ
khi cần.

Chuyển giao: dừng container cũ nhưng **giữ lại** để rollback.

```bash
docker stop edz-v2-production
docker update --restart=no edz-v2-production
# rollback:
docker update --restart=unless-stopped edz-v2-production && docker start edz-v2-production
docker stop edz-lite
```

Không chạy hai pipeline cùng lúc: cả hai đăng lên cùng kênh đích.

### 6.6 Cảnh báo, điều khiển hai chiều và watchdog máy chủ

**Người vận hành nhận gì** (tiếng Việt, text thuần, ≤3900 ký tự, nhóm điều
khiển `-1004306762566`):

- critical: unit pause cần kiểm tra (kèm gợi ý `resolve-part`), hết lượt thử,
  lỗi unit bất ngờ, đĩa thấp (nhắc lại mỗi ngày UTC), container dừng/OOM, run
  crash.
- warning: `unit.retry_wait` khi số lần thử đạt `EDZ_LITE_NOTIFY_RETRY_THRESHOLD`
  (mặc định 3), gom `Errors` mới, container restart/tạo lại/mất, đĩa thấp do
  watchdog báo.
- info: khởi động (mỗi boot id một lần), tổng kết định kỳ (mặc định 12 giờ;
  lần chạy đầu chỉ đặt mốc), phục hồi đĩa/container.

Sự kiện chống lặp bằng `event_key` trong `notifications`; tin info được giãn
cách bởi `EDZ_LITE_NOTIFY_MIN_INTERVAL`. Tin gửi lỗi nằm lại trong outbox và
thử lại có backoff — Telegram lỗi không bao giờ chặn pipeline.

**Lệnh hai chiều** (chỉ trong chat điều khiển, chỉ admin/creator nhóm được
`getChatMember` xác minh, hoặc ID trong `EDZ_LITE_CONTROL_ADMIN_IDS`; còn lại
bị từ chối):

| Lệnh | Tác dụng |
| --- | --- |
| `/pause [lý do]` | Đặt `meta.control.paused=1`; unit hiện tại chạy xong rồi pipeline dừng ở ranh giới unit kế tiếp. Ghi sự kiện `control.pause`. |
| `/resume` | Xóa cờ pause điều hành (`control.resume`). Unit `paused` do lỗi/hết lượt vẫn giữ nguyên, cần `run --retry-paused` / `resolve-part` như cũ. |
| `/scan` | Đặt mọi `scan_state.next_scan_at=now` và `meta.control.scan_pending=1` (`control.scan`); runner nhường chỗ ở ranh giới unit kế tiếp, entrypoint quét rồi chạy tiếp. |
| `/status` | Tóm tắt chỉ đọc: hàng đợi, số posted/duplicate/errors, trạng thái part, pause điều hành, unit paused, số thông báo, lần quét gần nhất. |
| `/help`, `/start` | Danh sách lệnh. |

**Kiểm tra cấu hình và gửi tin thử**:

```bash
# Preflight (reader, 4 bot, kênh đích, notify getMe/getChat/getChatMember, tóm tắt control)
docker run --rm --user 1000:1000 \
  --env-file /home/oumijia/edz-lite/edz-lite.env \
  -v /home/oumijia/edz-lite/data:/data \
  --entrypoint python oumijia/edz-lite:dev -m edz_lite check-senders

# Gửi tin thử thật (cần --confirm; gửi một tin [TEST])
docker exec edz-lite python -m edz_lite notify-test --confirm

# Xem outbox và phần điều khiển
docker exec edz-lite python -m edz_lite status --db /data/control.sqlite3
docker exec edz-lite python -m edz_lite notifications --db /data/control.sqlite3 --limit 20
```

**Watchdog máy chủ** (`scripts/edz-lite-watchdog.py`, chỉ stdlib, chạy ngoài
container):

```bash
# Dry-run: xem container + đĩa, in JSON, không gửi và không ghi state
/usr/bin/python3 /home/oumijia/edz-lite/repo/scripts/edz-lite-watchdog.py --dry-run

# Cài timer 60 giây từ template trong repo
sudo cp /home/oumijia/edz-lite/repo/scripts/systemd/edz-lite-watchdog.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edz-lite-watchdog.timer
systemctl list-timers edz-lite-watchdog.timer --no-pager
journalctl -u edz-lite-watchdog.service -n 20 --no-pager
```

Watchdog đọc token/chat/ngưỡng từ `/home/oumijia/edz-lite/edz-lite.env` (không
bao giờ in ra) và giữ state JSON + outbox cảnh báo thử lại ở
`/home/oumijia/edz-lite/watchdog-state.json` (quyền 600, cạnh file env). Nó
cảnh báo khi container `edz-lite` dừng hoặc bị OOM, khi `RestartCount`,
`StartedAt` hoặc container ID đổi, khi mất container, khi dung lượng trống của
`/home/oumijia/edz-lite/data` xuống dưới `EDZ_LITE_NOTIFY_DISK_MIN_GB` (nhắc
mỗi ngày), và khi phục hồi.

### 6.7 API kho EDZ cho Tool Oumijia ("Kho EDZ")

`run` đồng thời phục vụ API thư viện EDZ riêng (chỉ đọc) cho add-in EPLAN Tool
Oumijia khi có `EDZ_LITE_LIBRARY_TOKEN`. API tìm trên bảng công khai `Uploads`
và tải đúng tin nhắn trên kênh đích qua session reader. Nó nằm trong tiến trình
`run`, nên chỉ truy cập được khi pipeline đang chạy.

- Bind: chỉ loopback (`127.0.0.1:19475` mặc định). Từ Windows truy cập qua SSH
  tunnel (Bitvise `stnlc`) hoặc Tailscale Serve; không bao giờ mở listener
  công khai. Trong Docker, API bind `0.0.0.0` bên trong container
  (`EDZ_LITE_LIBRARY_ALLOW_NON_LOOPBACK=1`) và container chỉ publish ra
  loopback của host: `-p 127.0.0.1:19475:19475`; không bao giờ publish
  `0.0.0.0:19475`.
- Xác thực: `Authorization: Bearer <EDZ_LITE_LIBRARY_TOKEN>` cho mọi request.
- Endpoint: `GET /api/v1/health`, `GET /api/v1/edz?q=&brand=&limit=&offset=`,
  `GET /api/v1/edz/<artifact_id>`, `POST /api/v1/downloads`
  (`{"artifact_id":"u<STT>"}` hoặc `sha256` đã biết),
  `GET /api/v1/downloads/<job_id>`, `GET /api/v1/downloads/<job_id>/content`
  (hỗ trợ HTTP Range), `DELETE /api/v1/downloads/<job_id>`.
- Định danh artifact là `u<Uploads.STT>`. Telegram không lưu hash nội dung, nên
  SHA-256 trong catalogue để trống tới lần tải đã xác minh đầu tiên; server tính
  hash, kiểm tra dung lượng (và hash đã cache nếu có), client Windows kiểm tra
  lại dung lượng + SHA-256 trước khi lưu.

Phía Windows: Tool Oumijia "Kho EDZ" lưu kết nối trong
`%APPDATA%\Tool Oumijia\library-api\` gồm `base-url.txt` (URL thường) và
`token.dpapi` (DPAPI CurrentUser). Nhập `http://127.0.0.1:19475` và token một
lần trong "Kết nối"; token không bao giờ được lưu dạng rõ.

Tunnel (Windows, dùng khóa Bitvise sẵn có). Máy chủ được truy cập qua cầu
stunnel sẵn có `127.0.0.1:2222` (opentunnel.xyz); địa chỉ LAN trực tiếp
`192.168.1.4` có thể không tới được từ máy Wi-Fi:

```powershell
& 'C:\Program Files (x86)\Bitvise SSH Client\stnlc.exe' `
  -host=127.0.0.1 -port=2222 -user=oumijia -pk=g1 `
  -hostKeyFp=ED25519,SHA256:dYw5TIlhvFdOxu28McdA+Sm3mVUUXHFl9XdsGq27vWQ `
  -c2s=127.0.0.1,19475,127.0.0.1,19475 -unat
```

File `%APPDATA%\Tool Oumijia\tunnel\start-tunnel.cmd` chạy đúng lệnh này.
Kiểm tra nhanh từ Windows:

```powershell
Invoke-RestMethod http://127.0.0.1:19475/api/v1/health `
  -Headers @{ Authorization = "Bearer <token>" }
```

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

### Pause điều hành / quét cưỡng bức / cảnh báo watchdog

- `/pause` hợp tác: để unit hiện tại chạy xong. Khi `meta.control.paused=1`
  entrypoint nghỉ; `/resume` chỉ xóa cờ đó. Unit `paused` vẫn chặn hàng đợi và
  phải xử lý bằng `resolve-part` hoặc `run --retry-paused`.
- `/scan` chỉ đặt cursor đến hạn và cờ chờ; có hiệu lực ở ranh giới unit kế
  tiếp. Entrypoint chạy `scan --live` trước rồi mới `run`.
- Nếu nhóm điều khiển báo container `edz-lite` dừng hoặc đĩa thấp: kiểm tra
  `docker ps -a`, `docker logs --tail 100 edz-lite`,
  `journalctl -u edz-lite-watchdog.service -n 20` và file state JSON;
  watchdog sẽ thử lại cảnh báo chưa gửi ở các tick sau.

### Kho EDZ (Tool Oumijia) không kết nối được

- Kiểm tra tiến trình `run` đang chạy (`docker ps`, `docker logs --tail 50
  edz-lite`; container in `{"library_api": ...}` lúc bắt đầu run khi đã
  cấu hình) và tunnel đang chạy.
- `EDZ_LITE_LIBRARY_TOKEN` phải có trong môi trường container (≥32 ký tự);
  thiếu token thì API không khởi động.
- Thử `http://127.0.0.1:19475/api/v1/health` từ Windows kèm bearer token:
  `401` = sai token, connection refused = tunnel hoặc API đang tắt.
- Tải thư viện lỗi không ảnh hưởng pipeline; lỗi nằm trong
  `library_jobs.error` và `status` hiển thị số job thư viện.

## 8. Những điều tuyệt đối không làm

- Không sửa/xóa `/data/state-v2.sqlite3` hay service production.
- Không xóa tin nhắn Telegram.
- Không commit `.env`, session, token, DB, EDZ/7z mẫu, log.
- Không chạy live khi chưa phê duyệt; reader không dùng session user
  production; bot production chỉ được dùng để gửi đúng như Q11.
- Không ghi part trùng vào `Uploads` hay thêm sheet XLSX; chỉ dùng
  `duplicate_parts`.
- Không sửa tay `Downloads` cũ trong DB (chỉ nối thêm qua scan).
- Không đưa bot token, API hash hay đường dẫn session vào repo, log, SQLite
  hay tin thông báo/điều khiển; notifier tự che bí mật và
  `notifications`/`events`/`meta` không lưu bí mật.
- Không mở API kho EDZ ra giao diện công khai/LAN; chỉ loopback sau tunnel
  và không dán token vào chat, issue hay log.
