# 00 — Kế hoạch xây dựng lại EDZ trên SQLite

## Mục tiêu

Xây dựng lại sạch (clean-room) hệ thống điều khiển EDZ của OUMIJIA trên nền
SQLite, với bề mặt điều khiển công khai gồm đúng 3 bảng trùng khớp 1:1 với 3
sheet của `SQ_Lite_EDZ_2026-12-19.xlsx`:

| Bảng | Sheet | Vai trò |
| --- | --- | --- |
| `downloads` | Downloads | Hàng đợi nguồn: mỗi dòng Telegram cần tải và xử lý |
| `uploads` | Uploads | Kho đích đầy đủ (396.710 dòng) — cơ sở chống trùng |
| `errors` | Errors | Nhật ký lỗi nghiêm trọng, kèm nguồn cha và trạng thái vòng đời |

SQLite là kho chính. Workbook XLSX chỉ là bản xuất báo cáo (giữ nguyên định dạng
gốc: tiêu đề, màu, độ rộng cột, number format, freeze panes, autofilter).

## Nguyên tắc bất biến

1. **Tải đúng thứ tự**: xử lý theo thứ tự `Downloads` (STT tăng dần; STT là thứ
   tự dòng đơn điệu). Unit sau không được vượt unit trước.
2. **Downloads chỉ được nối thêm**: quét nguồn hàng tháng chỉ thêm dòng mới với
   STT tiếp nối; không sửa, không xóa dòng cũ.
3. **Không bao giờ xóa tin nhắn Telegram**: chỉ xóa file cục bộ.
4. **Lỗi nghiêm trọng**: ghi vào `Errors` (kèm nguồn cha), xóa phần lỗi cục bộ,
   xử lý tiếp các phần còn lại của nguồn, xóa file nguồn sau khi mọi phần của
   nguồn đã xử lý xong.
5. **Lỗi tạm thời** (mạng, FloodWait, timeout, file reference hết hạn): thử lại
   với backoff; không ghi `Errors`; hết số lần thì dừng (pause) tại unit đó để
   giữ nguyên thứ tự.
6. **Chống trùng tuyệt đối**: trước khi gửi, kiểm tra tên chuẩn hóa
   (basename + NFC + casefold) trong chỉ mục `upload_keys` dựng từ `Uploads`.
   Tên đã tồn tại → bỏ qua, kể cả khi kích thước khác. Mọi part bị bỏ qua vì
   trùng đều được ghi thành một dòng trong bảng nội bộ `duplicate_parts` của
   SQLite (chỉ để đối soát; không ghi vào `Uploads`, không thêm sheet XLSX).
7. **Gửi mơ hồ được đối soát trước khi gửi lại**: part được đánh dấu `posting`
   trước khi gửi; khi timeout/crash, tìm tên file trên kênh đích trước, không
   bao giờ gửi mù.
8. **Đăng song song trong một unit, giữ nguyên thứ tự unit**: tối đa 4 làn gửi
   (4 tài khoản bot publisher) hoạt động đồng thời cho các part của cùng một
   unit; unit sau không được vượt unit trước. Mọi thao tác với SQLite, kiểm tra
   trùng, đánh dấu `posting` và ghi kết quả do luồng chính thực hiện.

## Kiến trúc xử lý

### Unit

Một **unit** là đơn vị nhỏ nhất, xử lý theo thứ tự:

- một dòng đơn lẻ (EDZ hoặc 7z đơn), hoặc
- một bộ 7z nhiều phần hoàn chỉnh (mọi dòng cùng tên bộ).

Unit được khóa xác định (`row:<STT>`, `set:<tên bộ chuẩn hóa>`) và tạo trong
một `BEGIN IMMEDIATE` duy nhất. Chạy lại planner là idempotent.

### Origin và part

- **Origin**: một file EDZ bên trong nguồn (EDZ trực tiếp, EDZ lồng trong 7z,
  hoặc EDZ con của bundle).
- **Part**: một EDZ đầu ra có thể đăng, sau khi tách bằng `edzsplit split
  --closure full --strict-part --jobs 1` (hoặc EDZ đã sẵn một part).

Luồng nội dung (xử lý và đăng xen kẽ từng origin):

1. Tải nguồn theo `(chat_id, message_id)` vào thư mục làm việc.
2. `7z l` có kiểm soát đường dẫn thành viên + `7z t` cho file nguồn.
3. Với từng EDZ trong 7z (theo thứ tự): giải nén đúng EDZ đó bằng
   `7z x -so -spd`, `edzsplit inspect --json`; nếu `partPackages == 1` →
   verify và đăng nguyên file; nếu `> 1` → `edzsplit split --jobs 1`, rồi
   verify từng output (7z test + `edzsplit verify` + inspect
   `partPackages == 1` + size > 0 + sha256). Các part hợp lệ được ghi vào
   `output_parts` ngay; bản EDZ lồng được xóa sau khi đăng ký xong.
4. Sau mỗi origin, nếu số part `ready` đủ lấp đầy các làn gửi (hoặc đã hết
   origin) thì đăng ngay các part đó theo thứ tự tự nhiên của tên file; part
   đăng xong/trùng/lỗi bị xóa khỏi đĩa ngay. Với 1 làn: giải nén → tách →
   đăng → giải nén EDZ kế tiếp. File nguồn trên cùng chỉ bị xóa khi unit kết
   thúc.
5. `content_done=1` được ghi ngay khi origin cuối cùng xử lý xong, **trước**
   khi đăng lô cuối, để lỗi mạng/FloodWait khi đăng thử lại không phải tải
   lại nguồn hay test lại 7z.

### Đăng song song 4 làn (sender pool)

- **Reader** (session user riêng `TG_SESSION`) chỉ tải nguồn, quét nguồn hàng
  tháng và tra cứu kênh đích.
- **Sender pool** gồm tới 4 bot publisher (`TG_SENDER_COUNT=4`,
  `TG_SENDER_<n>_SESSION` + `TG_SENDER_<n>_TOKEN`) đăng part song song trong
  cùng một unit; mỗi làn tự nghỉ `send_delay` sau khi gửi xong mới được trả
  lại pool. Không chia sẻ một Telethon client giữa các luồng.
- Luồng chính giữ toàn bộ ghi SQLite: kiểm tra trùng, đánh dấu `posting`, ghi
  `Uploads`/`duplicate_parts`/`Errors` và dọn file cục bộ. Worker chỉ gọi mạng.
- Lỗi tạm thời hoặc gửi mơ hồ: ngừng nạp part mới, chờ các lời gọi đang bay
  kết thúc và ghi nhận, đưa part chưa gửi được về `ready` rồi mới pause/retry.
- `--parallel-posts` bị chặn trên bởi số sender thực tế (không có pool thì
  luôn tuần tự), tránh đánh dấu `posting` cho part còn phải chờ làn gửi.
- `check-senders` xác minh reader + 4 bot + kênh đích mà không gửi tin nào.

### Thư mục làm việc

```
<data_dir>/work/units/<unit_key băm>/
    sources/            file nguồn đã tải
    origins/<origin>/   EDZ trung gian, log split
    parts/<origin>/     EDZ đầu ra đã verify
```

Thư mục unit bị xóa khi unit hoàn tất. Khóa tiến trình:
`<data_dir>/pipeline.lock`. Log split: `<data_dir>/logs/split-<sha16>.jsonl`.

## Chính sách lỗi

| Nhóm | Ghi `Errors` | Xóa |
| --- | --- | --- |
| 7z/EDZ hỏng, không đọc được | Có | Phần lỗi |
| Thiếu phần trong bộ 7z | Có | Phần thiếu (đánh dấu) |
| 7z không chứa EDZ | Có | Nguồn |
| edzsplit/verify thất bại | Có | Phần lỗi |
| Output không hợp lệ (rỗng, sai part package, tên không an toàn) | Có | Output đó |
| Telegram từ chối vĩnh viễn | Có | Part |
| Mạng/FloodWait/timeout/hết hạn reference | Không | Không |

Phân cấp ghi lỗi:

- **Mức nguồn (archive-level)** khi cả nguồn không dùng được: 7z hỏng, thiếu
  volume, 7z không có EDZ, EDZ đầu nguồn hỏng/verify fail, split rc != 0.
  `Tên tệp / Part` = tên nguồn; trạng thái cuối `Đã xóa file nguồn`.
- **Mức part** khi một output cụ thể hỏng: `Tên tệp / Part` = tên part/EDZ con;
  `File nguồn` = tên nguồn cấp trên; trạng thái cuối `Đã xóa EDZ lỗi; đã xóa file nguồn`.

Vòng đời `Trạng thái`: khi ghi lỗi là `Đã xóa EDZ lỗi`; dọn dẹp unit xong sẽ cập
nhật thành trạng thái cuối.

## Quét nguồn hàng tháng

- Quét 3 chat nguồn đã xác nhận trong workbook.
- Con trỏ = Message ID lớn nhất đã thấy cho từng chat (khởi tạo từ dữ liệu
  Downloads hiện có), lưu trong bảng nội bộ `scan_state`.
- Chỉ nối thêm tệp tài liệu; phân loại giống workbook: `EDZ`, `7z đơn`,
  `7z nhiều phần` (regex `^(.+\.7z)\.(\d{3,})$`, không phân biệt hoa thường),
  còn lại `Khác`.
- Lịch quét kế tiếp: đầu tháng sau (`next_scan_at`).

## Thông báo vận hành, điều khiển hai chiều và watchdog máy chủ

- **Outbox nội bộ**: bảng `notifications` (schema phiên bản 2) lưu mọi cảnh báo
  với `event_key` duy nhất, sổ thử lại và trạng thái gửi. Bảng không bao giờ
  xuất XLSX và không đụng 3 bảng công khai. Gửi qua Telegram Bot API (text
  thuần, tiếng Việt, ~3900 ký tự, không để token trong log).
- **Cảnh báo**: unit pause cần kiểm tra / hết lượt / lỗi bất ngờ; retry đạt
  ngưỡng (mặc định 3 lần); gom `Errors` mới theo con trỏ; đĩa thấp mỗi ngày +
  phục hồi; khởi động theo boot id; tổng kết định kỳ (mặc định 12 giờ); crash
  bất ngờ khi `run`. Sự kiện chống lặp theo khóa, tin info được giãn cách.
- **Lệnh hai chiều** từ nhóm điều khiển hiện có “OUMIJIA EDZ Control”
  (`-1004306762566`): `/pause [lý do]`, `/resume`, `/scan`, `/status`,
  `/help` (chỉ admin/creator nhóm, xác minh fail-closed). `/pause` hợp tác:
  unit hiện tại chạy xong rồi pipeline dừng ở ranh giới unit kế tiếp;
  `/resume` chỉ xóa cờ điều hành (unit pause do lỗi giữ nguyên); `/scan` đặt
  mọi kênh nguồn đến hạn quét ngay và nhường chỗ ở ranh giới unit kế tiếp.
- **Watchdog máy chủ** (`scripts/edz-lite-watchdog.py` + template systemd
  timer): kiểm tra container `edz-lite` (dừng/OOM, restart, mất container) và
  dung lượng đĩa trống trên host mỗi 60 giây, có outbox cảnh báo tự thử lại.
- **Nguyên tắc cô lập**: lỗi thông báo, điều khiển hay watchdog không bao giờ
  làm dừng hay thay đổi việc xử lý.

## API kho EDZ cho Tool Oumijia

- **Mục đích**: để add-in EPLAN Tool Oumijia ("Kho EDZ") tìm trong kho EDZ đã
  đăng và tải file từ kênh đích Telegram.
- **Vị trí**: `edz_lite/library.py`, do tiến trình `run` phục vụ qua session
  reader dùng chung khi có `EDZ_LITE_LIBRARY_TOKEN`. Chỉ loopback
  (`127.0.0.1:19475`); từ Windows truy cập qua SSH tunnel hoặc Tailscale Serve,
  không bao giờ mở listener công khai.
- **Catalogue**: bảng công khai `Uploads`, chỉ đọc. Định danh artifact là
  `u<STT>`; SHA-256 được tính ở lần tải đã xác minh đầu tiên (Telegram không
  lưu hash nội dung) và cache trong bảng nội bộ `library_hashes`.
- **Job tải**: bảng nội bộ `library_jobs`; tải đúng `(chat_id, message_id)`
  trên kênh đích qua reader, kiểm tra dung lượng với `Uploads`, tính hash và
  phục vụ với HTTP Range. File đã xác minh được cache
  `EDZ_LITE_LIBRARY_JOB_HOURS` (mặc định 24 giờ).
- **Nguyên tắc cô lập**: lỗi thư viện không bao giờ dừng hay thay đổi việc xử
  lý; ba bảng công khai, bản xuất XLSX và lịch sử dòng không bị thay đổi.

## Các pha thực hiện

- **Pha 0** — Môi trường: repo sạch trên nhánh `feat/sqlite-control-pipeline`,
  venv, binary `7z`/`edzsplit`, dữ liệu mẫu.
- **Pha 1** — Nạp dữ liệu: `import` workbook → SQLite; `reconcile` đối chiếu
  từng ô với nguồn; `export` và đối chiếu lại.
- **Pha 2** — Khô (dry-run): `plan` (14.827 unit), `preview`, `status`; kiểm
  tra thứ tự, bộ 7z thiếu phần, đối tượng bị bỏ qua.
- **Pha 3** — Chạy thật (chờ phê duyệt): phiên Telethon riêng, `run --live`
  theo giới hạn, đối soát trùng, xử lý lỗi, `export` cập nhật workbook.
- **Pha 4** — Bàn giao: cập nhật tài liệu, Draft PR, giám sát.

## Tiêu chí nghiệm thu

- Import/export/reconcile: 15.247 Downloads + 396.710 Uploads khớp từng ô.
- `plan`: 14.827 unit = 14.775 chờ xử lý + 49 `Khác` + 3 bộ quá lớn bị bỏ qua.
- Unit đầu tiên là dòng STT 1 (`B&R Industrial Automation.7z`).
- Mọi part trùng được ghi đủ trong `duplicate_parts` (không ghi vào `Uploads`
  hay XLSX); 4 bot đăng song song trong unit, giữ nguyên thứ tự unit.
- Không có thao tác nào xóa tin nhắn Telegram hay đụng `state-v2.sqlite3`.
- Bộ test `edz_lite` xanh trên máy chủ; không hồi quy test legacy.
