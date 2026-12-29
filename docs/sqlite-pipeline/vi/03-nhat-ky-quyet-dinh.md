# 03 — Nhật ký quyết định

Các quyết định dưới đây được chốt trong quá trình xây dựng và được ghi lại kèm
lý do để người bảo trì sau hiểu vì sao chứ không chỉ thấy gì.

## Q1. SQLite là kho chính, XLSX chỉ là bản xuất báo cáo

- **Bối cảnh**: workbook Excel là nguồn duy nhất hiện tại nhưng không an toàn
  cho cập nhật đồng thời, không có giao dịch, khó truy vấn trạng thái.
- **Quyết định**: 3 bảng công khai (`downloads`, `uploads`, `errors`) ánh xạ 1:1
  sang 3 sheet đúng thứ tự cột và header; các bảng nội bộ giữ trạng thái xử lý.
  `SQ_Lite_EDZ_2026-12-19.xlsx` chỉ là nguồn sự thật lần nạp đầu tiên.
- **Hệ quả**: mọi ghi dùng giao dịch `BEGIN IMMEDIATE`; xuất XLSX giữ nguyên
  style gốc để người dùng không phải học định dạng mới.

## Q2. Danh tính chống trùng = tên file chuẩn hóa

- **Bối cảnh**: `Uploads` có 6.761 nhóm tên trùng (trùng chính xác) và không
  được có ràng buộc UNIQUE trên `file_name` vì phải giữ nguyên dữ liệu gốc.
- **Quyết định**: khóa trùng = basename + NFC + casefold, đúng như guard legacy
  (spec V.2), lưu trong bảng nội bộ `upload_keys`. Tên đã tồn tại → bỏ qua kể
  cả khi kích thước khác. Mỗi part bị bỏ qua được ghi thêm một dòng vào bảng
  nội bộ `duplicate_parts` (xem Q16).
- **Hệ quả**: dữ liệu `Uploads` gốc bất biến; vẫn chống được biến thể hoa
  thường/Unicode trong tương lai. Trong dữ liệu hiện tại, chuẩn hóa cho ra đúng
  các nhóm trùng như so sánh thô.

## Q3. Phân loại lỗi nghiêm trọng và vòng đời `Errors`

- **Quyết định**: ghi `Errors` cho: 7z/EDZ hỏng, thiếu phần bộ 7z, 7z không có
  EDZ, edzsplit/verify thất bại, output không hợp lệ, loại không hỗ trợ,
  Telegram từ chối vĩnh viễn. Lỗi hạ tầng/tạm thời (không tìm thấy tool,
  timeout, mạng, FloodWait, reference hết hạn) chỉ thử lại, không ghi lỗi.
- **Vòng đời trạng thái**: ghi `Đã xóa EDZ lỗi` → khi unit dọn dẹp xong cập nhật
  `Đã xóa file nguồn` (mức nguồn) hoặc `Đã xóa EDZ lỗi; đã xóa file nguồn`
  (mức part).
- **Hệ quả**: `Errors` chỉ chứa sự cố thật, không bị nhiễu bởi lỗi mạng tạm
  thời; trạng thái phản ánh đúng việc dọn dẹp cục bộ.

## Q4. Gán lỗi mức nguồn hay mức part

- **Quyết định**: mức nguồn khi cả nguồn không dùng được (7z hỏng, thiếu
  volume, không có EDZ, EDZ đầu nguồn hỏng/verify fail, split rc != 0). Mức
  part khi chỉ một output hỏng (EDZ con lỗi, output split không verify được,
  output rỗng/sai part package, Telegram từ chối).
- **Hệ quả**: `Tên tệp / Part` luôn chỉ đúng thứ hỏng; `File nguồn` vẫn truy
  được về nguồn gốc.

## Q5. Bỏ qua 49 dòng `Khác` và 3 bộ 7z quá lớn

- **Bối cảnh**: 49 dòng không phải EDZ/7z; 3 bộ quá lớn: `LS Electric.7z`
  (672,41 GB / 162 phần), `Schneider Electric.7z` (271,21 GB / 65),
  `Mitsubishi.7z` (208,44 GB / 50).
- **Quyết định**: đánh dấu nội bộ `unsupported_kind` / `oversized_set`, không
  tải, không ghi `Errors`, giữ nguyên dòng. Có thể bật lại 3 bộ sau này.
- **Hệ quả**: 14.827 unit = 14.775 chờ xử lý + 52 bị bỏ qua.

## Q6. Thứ tự nghiêm ngặt và dừng khi lỗi tạm thời

- **Quyết định**: runner luôn chọn unit chưa kết thúc có `unit_order` nhỏ nhất.
  Unit `retry_wait` chặn các unit sau cho đến khi đến hạn; hết `max_attempts`
  → `paused` và dừng cả hàng đợi (không bỏ qua). Chỉ nối lại bằng
  `run --retry-paused` (hoặc `resolve-part`).
- **Hệ quả**: thứ tự tải của `Downloads` được bảo toàn tuyệt đối, đổi lại một
  unit lỗi có thể chặn tiến trình cho đến khi người vận hành xử lý.

## Q7. Giao thức đăng an toàn

- **Quyết định**: kiểm tra trùng ngay trước khi gửi; đánh dấu part `posting`
  trong giao dịch trước lời gọi mạng; thành công → chèn dòng `Uploads` + đánh
  dấu `posted` trong cùng giao dịch. Gửi mơ hồ/crash → tìm tên file trên kênh
  đích; thấy → ghi nhận đã đăng; không thấy → giữ `posting`, pause, chờ
  `resolve-part --action posted|retry`.
- **Hệ quả**: không bao giờ gửi trùng do retry mù; người vận hành là người
  quyết định cuối cùng khi không chắc chắn. Khi đăng song song (Q15), giao thức
  này vẫn do luồng chính thực hiện tuần tự cho từng part; part gửi lỗi tạm thời
  chưa được ghi nhận sẽ được đưa về `ready` sau khi các lời gọi đang bay kết
  thúc.

## Q8. Nguồn tải chỉ được nối thêm, con trỏ quét theo Message ID

- **Quyết định**: mỗi tháng quét 3 chat nguồn từ con trỏ `last_message_id`
  (khởi tạo bằng Message ID lớn nhất đã có trong Downloads cho chat đó); dòng
  mới nhận STT = `MAX(STT)+1`; bỏ qua message đã có theo `(chat_id, message_id)`.
- **Hệ quả**: không bao giờ sửa/xóa dòng cũ, không tạo dòng trùng khi quét lại.

## Q9. Bố cục thư mục làm việc và dọn dẹp

- **Quyết định**: `<data_dir>/work/units/<unit_key băm>/{sources,origins,parts}`;
  xóa toàn bộ cây unit khi unit kết thúc; dọn output cũ chưa commit khi chạy lại
  origin; khóa tiến trình `<data_dir>/pipeline.lock`.
- **Hệ quả**: chạy lại sau crash an toàn (idempotent), không tích tụ rác.

## Q10. CLI tối thiểu, mọi thao tác thật đều phải khai báo

- **Lệnh**: `import`, `export`, `reconcile`, `plan`, `preview`, `status`,
  `scan --live|--preview`, `run --live`, `resolve-part`, `check-tools`,
  `login-live`.
- **Quyết định**: `run`/`scan` từ chối chạy nếu thiếu `--live` (scan có thêm
  `--preview`); `login-live` bắt buộc `--confirm` và dùng session riêng.
- **Hệ quả**: không thể vô tình gọi Telegram; mọi thao tác thật đều lộ rõ trên
  dòng lệnh.

## Q11. Thông tin xác thực chỉ qua biến môi trường

- **Quyết định**: Telethon dùng `TG_API_ID`, `TG_API_HASH`, `TG_SESSION`;
  không in, không ghi vào SQLite/log/repo. Session reader luôn là session user
  riêng, không dùng lại session production.
- **Ngoại lệ được chủ dự án phê duyệt (2026-12-20)**: 4 tài khoản bot publisher
  production (`publisher-v2-1..4.session` + token tương ứng) được dùng lại làm
  sender pool để đăng song song; cấu hình qua `TG_SENDER_COUNT`,
  `TG_SENDER_<n>_SESSION`, `TG_SENDER_<n>_TOKEN` (tùy chọn
  `TG_SENDER_API_ID`/`TG_SENDER_API_HASH`), nạp từ file env ngoài repo (quyền
  600) hoặc secret runtime. Các bot chỉ được dùng để gửi, không tải/quét.
- **Hệ quả**: logs và DB không bao giờ chứa bí mật; reader vẫn tách biệt hoàn
  toàn với các tài khoản đăng.

## Q12. Số thực trong XLSX so sánh theo độ chính xác 16 chữ số

- **Bối cảnh**: openpyxl ghi ô số bằng `%.16g`, nên một double có thể mất bit
  cuối khi xuất báo cáo; SQLite vẫn giữ chính xác.
- **Quyết định**: `reconcile` so cột `Dung lượng (GB)` theo biểu diễn `%.16g`
  thay vì bằng tuyệt đối. Đây là độ chính xác tối đa mà file XLSX do openpyxl
  tạo ra có thể mang.
- **Hệ quả**: DB là nguồn chính xác; workbook là báo cáo và vẫn phát hiện được
  mọi khác biệt lớn hơn 1 ulp.

## Q13. Định dạng lỗi không an toàn

- **Quyết định**: `safe_basename` kiểm tra toàn bộ đường dẫn đầu vào, nên
  `../Part.edz` bị từ chối thay vì lặng lẽ thành `Part.edz`.
- **Hệ quả**: member 7z có traversal không thể lọt qua bước đặt tên.

## Q14. Nhánh làm việc và PR

- **Quyết định**: làm trên `feat/sqlite-control-pipeline`, mở Draft PR vào
  `main`; chỉ merge khi chủ dự án phê duyệt; không thay đổi `main` trực tiếp.
- **Hệ quả**: thay đổi được theo dõi và review trước khi vào nhánh chính.

## Q15. Đăng song song 4 làn trong từng unit

- **Bối cảnh**: một unit (ví dụ `row:1`) có hàng nghìn part; đăng tuần tự với
  `send_delay` 0,5 giây vẫn mất khoảng 2 giờ/unit. Chủ dự án đã có sẵn 4 bot
  publisher hoạt động ổn định trong hệ production cũ.
- **Quyết định**: dùng lại 4 bot đó làm sender pool (`SenderPoolTransport`):
  hàng đợi thread-safe gồm 4 sender, mỗi làn độc quyền một Telethon client;
  mỗi làn tự nghỉ `send_delay` sau khi gửi trước khi trả lại pool
  (`paces_sends = True` nên processor không nghỉ thêm). Reader session riêng
  đảm nhiệm tải/quét/tra cứu. Thứ tự unit vẫn nghiêm ngặt; trong cùng một unit
  các part được gửi đồng thời tối đa `--parallel-posts` (bị chặn trên bởi số
  sender; không có pool thì tuần tự). Luồng chính giữ toàn bộ ghi SQLite; khi
  có lỗi tạm thời/mơ hồ thì ngừng nạp part mới, gom kết quả các lời gọi đang
  bay rồi mới pause/retry.
- **Hệ quả**: tăng thông lượng đáng kể mà không thay đổi thứ tự tải/đăng giữa
  các unit và không chia sẻ client Telethon giữa các luồng. Cần chạy
  `check-senders` trước khi chạy live để xác minh đủ 4 bot + reader + kênh đích.

## Q16. Ghi nhận part trùng trong SQLite (`duplicate_parts`), không ghi XLSX

- **Bối cảnh**: trước đây part trùng chỉ được đánh dấu nội bộ
  (`output_parts.status='duplicate'`), khó truy vấn và đối soát; chủ dự án yêu
  cầu mọi part trùng phải được lưu rõ ràng trong SQLite nhưng **không** thêm
  sheet/cột vào workbook và không ghi vào `Uploads`.
- **Quyết định**: thêm bảng nội bộ `duplicate_parts(id, unit_key, part_name,
  part_name_norm, source_file, size_bytes, matched_upload_stt,
  matched_message_id, detected_at)` với ràng buộc UNIQUE
  `(unit_key, part_name_norm)`. Mỗi lần part bị bỏ qua vì trùng, processor ghi
  một dòng qua `record_duplicate()` (kèm STT/message_id của dòng `Uploads` khớp
  đầu tiên). Khi schema được mở ở chế độ đọc-ghi, `_backfill_duplicate_parts()`
  tự bù các part trùng cũ bằng `INSERT OR IGNORE` (idempotent, giữ
  `detected_at` lần đầu). Lệnh chỉ đọc `duplicates` liệt kê/lọc theo unit;
  `status` trả thêm `duplicate_parts` (trả 0 nếu DB cũ chưa có bảng).
- **Hệ quả**: dữ liệu trùng truy vấn được bằng SQL/CLI, không đụng 3 sheet công
  khai, không làm thay đổi `Uploads`/`Errors`; DB cũ tự backfill khi mở bằng
  bản mới.

## Q17. Giải nén → tách → đăng xen kẽ theo từng origin

- **Bối cảnh**: bản đầu của `edz-lite` giải nén/tách toàn bộ 7z rồi mới đăng,
  nên 7z lớn (ví dụ `Balluff IEC+NFPA.7z` 1,78 GB) phải chờ hết mọi EDZ con
  mới có bài đầu tiên và chiếm đĩa tạm bằng toàn bộ nội dung đã giải nén +
  output split. Bản production cũ `edz-v2-production` đăng ký từng output bền
  vững ngay và để publisher chạy độc lập, nên vừa đăng vừa xử lý tiếp.
- **Quyết định**: trong một unit, xử lý từng origin một: giải nén đúng EDZ đó
  (hoặc dùng EDZ trực tiếp), inspect/split (`--jobs 1` — lấy từ `split_one`
  của bản cũ), verify, ghi `output_parts`; đăng ngay khi số part `ready` đủ
  lấp đầy các làn gửi (hoặc sau origin cuối); xóa file part đã đăng/trùng/lỗi
  và bản EDZ lồng ngay sau khi đăng ký. File nguồn cấp trên giữ đến khi
  `_finish_unit` dọn cả cây. Đánh `content_done=1` ngay sau origin cuối, trước
  khi đăng lô cuối, để retry lỗi gửi không tải lại nguồn/test lại 7z.
- **Đã xem xét nhưng chưa lấy từ bản production cũ** (ứng viên cho vòng sau):
  tách từng part bằng `edzsplit split --from-file --strict-part
  --verify-structural --fix-refs never --jobs 1` (giảm thêm đỉnh đĩa trong một
  EDZ nhiều part nhưng phải mở lại archive mỗi part); kiểm tra headroom đĩa
  trước khi giải nén + trạng thái `deferred/held`; cooldown FloodWait lưu bền
  (`flood_until` không rút ngắn); đối soát đích fail-closed theo caption
  `^SHA-256: <64hex>$` + kích thước; chính sách delay/rate theo lịch.
- **Hệ quả**: RAM gần như không đổi (Telethon/7z streaming theo chunk), nhưng
  đỉnh đĩa tạm giảm còn xấp xỉ một EDZ + output split của nó thay vì toàn bộ
  7z, và bài đầu tiên lên sớm hơn nhiều. Đánh đổi: nếu lỗi gửi tạm thời giữa
  chừng, lần thử lại phải list/test lại file 7z nguồn (các origin đã xong được
  bỏ qua nhờ `origin_items`), và archive dạng solid có thể bị giải nén lại
  từ đầu cho mỗi EDZ con.

## Q18. Thông báo vận hành, điều khiển hai chiều và watchdog máy chủ

- **Bối cảnh**: khi chạy live cần người vận hành nhìn thấy tình trạng và điều
  khiển cơ bản mà không cần SSH. Yêu cầu: cảnh báo Telegram khi pause, retry
  đến ngưỡng, có `Errors` mới, đĩa thấp, khởi động, tổng kết định kỳ và crash;
  lệnh hai chiều `/pause [lý do]`, `/resume`, `/scan`, `/status` từ nhóm điều
  khiển hiện có “OUMIJIA EDZ Control” (`-1004306762566`, token Bot 4). Nguyên
  tắc cứng: chỉ Bot API, text thuần, tiếng Việt, ~3900 ký tự, không để lộ
  token/session/API hash trong repo, chat, log hay SQLite; lỗi gửi thông báo
  không bao giờ được làm dừng pipeline; không được thay đổi 3 bảng công khai,
  bản xuất XLSX hay lịch sử dòng.
- **Quyết định**:
  - Thêm bảng nội bộ `notifications` (`SCHEMA_VERSION=2`) làm outbox bền vững:
    `event_key UNIQUE`, `category`, `severity`, `unit_key`, `subject`, `body`,
    `state` (`pending/sending/sent/failed`), sổ thử lại (`attempts`,
    `next_attempt_at`, `last_error`) và mốc thời gian (`created_at`,
    `updated_at`, `sent_at`, `sent_message_id`). Bảng không bao giờ được xuất
    XLSX và không trộn với `downloads`/`uploads`/`errors`.
  - `edz_lite/notify.py` gọi Bot API bằng `urllib` chuẩn (text thuần, không
    `parse_mode`, cắt còn tối đa 3900 ký tự, che `<BOT_TOKEN>` trong mọi lỗi).
    Thứ tự token: `EDZ_LITE_NOTIFY_TOKEN` → `TG_SENDER_4_TOKEN` →
    `TG_SENDER_1_TOKEN`; chat đích mặc định `-1004306762566`
    (`EDZ_LITE_NOTIFY_CHAT_ID`).
  - Nguồn sự kiện và khóa chống lặp: `pause:<unit>:<event_id>` cho
    `unit.manual_review` / `unit.paused_exhausted` / `unit.unexpected_error`
    (critical); `retry:<unit>:<event_id>` cho `unit.retry_wait` chỉ khi
    `attempts >= EDZ_LITE_NOTIFY_RETRY_THRESHOLD` (mặc định 3);
    `errors:<first>-<last>` gom lỗi mới theo con trỏ `notify.error_cursor`
    (lần đầu chỉ đặt con trỏ, trừ khi `EDZ_LITE_NOTIFY_BACKLOG=1`);
    `disk:low:<ngày>` mỗi ngày UTC một lần và `disk:recovered:<iso>`;
    `startup:<boot_id>` mỗi lần container khởi động; `summary:<bucket>` mỗi
    `EDZ_LITE_NOTIFY_SUMMARY_HOURS` (mặc định 12 giờ, lần gọi đầu chỉ đặt mốc;
    gọi thủ công thêm `:manual:<ts>`); `crash:<boot_id>:<ts>` khi `run` lỗi
    bất ngờ.
  - Gửi tin: lấy các dòng đến hạn theo mức ưu tiên (critical → warning → info),
    giãn thông báo info qua `notify.last_info_at` + `EDZ_LITE_NOTIFY_MIN_INTERVAL`
    (mặc định 300 giây), mỗi lượt tối đa `EDZ_LITE_NOTIFY_MAX_PER_RUN` (mặc
    định 10), lỗi tạm thời thử lại có backoff (tôn trọng FloodWait
    `retry_after`, tối đa `EDZ_LITE_NOTIFY_MAX_ATTEMPTS` mặc định 5), lỗi 4xx
    vĩnh viễn đánh failed ngay, tự reset dòng `sending` kẹt; `tick()` cô lập
    từng nguồn sự kiện để lỗi thông báo không bao giờ làm hỏng `run`.
    Entrypoint chạy `notify-daemon` nền, xếp thông báo khởi động và bỏ qua lỗi
    của helper.
  - Điều khiển hai chiều (`edz_lite/control.py`, `control-bot`): long-poll Bot
    API, offset lưu ở `meta.control.update_offset`. Chỉ nhận lệnh từ chat điều
    khiển và chỉ từ admin/creator nhóm xác minh bằng `getChatMember` (cache
    60 giây, fail closed) hoặc ID trong `EDZ_LITE_CONTROL_ADMIN_IDS`; chấp nhận
    ID admin ẩn danh `1087968824` từ cùng chat. Bỏ qua chat khác, bot khác,
    tin không phải lệnh và lệnh gửi cho bot khác; người không phải admin nhận
    tin từ chối. Lệnh: `/pause [lý do]` đặt `meta.control.paused=1` (kèm
    `paused_by/at/reason`, sự kiện `control.pause`); `/resume` chỉ xóa cờ điều
    hành (sự kiện `control.resume`; unit `paused` do lỗi giữ nguyên); `/scan`
    đặt mọi `scan_state.next_scan_at=now`, `meta.control.scan_pending=1` và sự
    kiện `control.scan` (xóa bởi `cmd_scan` với sự kiện `control.scan_cleared`);
    `/status` chỉ đọc; `/help` và `/start` trả danh sách lệnh.
  - Phối hợp pipeline: `PipelineConfig.pause_check` được kiểm tra lúc bắt đầu
    `run` và ở mỗi ranh giới unit, không bao giờ giữa unit; trả
    `operator_pause` hoặc `scan_due`; lỗi bất ngờ bị bỏ qua. Unit hiện tại luôn
    chạy xong. Entrypoint nghỉ chờ khi đang pause và chạy `scan` trước `run` kế
    tiếp khi `/scan` đặt cờ chờ.
  - Watchdog máy chủ: `scripts/edz-lite-watchdog.py` (chỉ stdlib) chạy từ
    template `scripts/systemd/edz-lite-watchdog.service` + `.timer` mỗi 60
    giây trên host Docker, đọc file env quyền 600, kiểm tra container
    `edz-lite`, cảnh báo khi container dừng/OOM (nhắc mỗi ngày), RestartCount /
    StartedAt / container ID thay đổi, mất container, đĩa dưới
    `EDZ_LITE_NOTIFY_DISK_MIN_GB` (mặc định 20 GB, nhắc mỗi ngày) và khi phục
    hồi. Trạng thái + outbox nằm ở `/home/oumijia/edz-lite/watchdog-state.json`;
    gửi lỗi được thử lại có backoff; `--dry-run` không ghi state, không gửi.
  - CLI/quan sát: `status` thêm `notifications`, `control`,
    `recent_notifications`; lệnh chỉ đọc `notifications`; `notify-test
    --confirm`, `notify-startup`, `notify-summary`, `notify-dispatch`,
    `notify-daemon`, `control-bot`; `check-senders` thêm preflight thông báo
    (`getMe`, `getChat`, `getChatMember` cảnh báo quyền admin, không gửi tin).
- **Hệ quả**: người vận hành nhận cảnh báo chống lặp và có thể pause/resume/yêu
  cầu quét ngay từ nhóm điều khiển hiện có; outbox kiểm tra được bằng SQLite;
  3 bảng công khai, bản xuất XLSX và lịch sử dòng không bị đụng; Telegram lỗi
  chỉ làm chậm cảnh báo chứ không chặn xử lý; token không bị lưu hay in ra.

## D19. API kho EDZ cho Tool Oumijia trên Uploads + kênh đích

- **Bối cảnh**: Tool Oumijia (add-in EPLAN) có cửa sổ "Kho EDZ" nói chuyện với
  một API HTTP riêng có bearer token (`/api/v1/...`) trên kho EDZ lưu ở
  Telegram. Client của nó được viết cho API edzbot cũ (bảng `artifacts`); sau
  khi chuyển sang edz-lite, bot cũ ngừng nhưng kênh đích không đổi. Chủ dự án
  yêu cầu kết nối Tool để tải EDZ từ Telegram.
- **Quyết định**:
  - Phục vụ API từ edz-lite (`edz_lite/library.py`) trong tiến trình `run` để
    dùng chung session reader; chỉ loopback (mặc định `127.0.0.1:19475`),
    bearer token tối thiểu 32 ký tự (`EDZ_LITE_LIBRARY_TOKEN`, không bao giờ in
    ra), tắt API nếu thiếu token.
  - Catalogue là bảng công khai `Uploads`, chỉ đọc. Tìm theo tên file; bộ lọc
    hãng chỉ là gợi ý dựa trên ghi chú nguồn.
  - Định danh artifact là `u<Uploads.STT>`. Telegram không lưu SHA-256 nội
    dung, nên hash catalogue để trống tới lần tải đã xác minh đầu tiên; server
    tự tính, kiểm tra dung lượng (và hash đã cache nếu có) và cache trong
    `library_hashes` (điền sẵn từ `output_parts`). Client Windows được sửa để
    gửi `artifact_id` và kiểm tra lại dung lượng + SHA-256 do server tính
    trước khi lưu.
  - Chỉ dùng bảng nội bộ: `library_jobs` (trạng thái job, đường dẫn cache đã
    xác minh, hạn dùng) và `library_hashes`. Ba bảng công khai, bản xuất XLSX
    và lịch sử dòng không bị thay đổi.
  - Job tải đúng `(chat_id, message_id)` trên kênh đích qua transport reader,
    phục vụ file đã xác minh với HTTP Range và cache
    `EDZ_LITE_LIBRARY_JOB_HOURS` (mặc định 24 giờ). Lỗi chỉ nằm trong dòng job,
    không bao giờ dừng pipeline.
  - Client Windows truy cập API loopback qua SSH tunnel (Bitvise `stnlc`, khóa
    sẵn có) và lưu URL dạng thường + token bằng DPAPI CurrentUser trong
    `%APPDATA%\Tool Oumijia\library-api\`.
- **Hệ quả**: Tool Oumijia tìm và tải mọi EDZ đã đăng từ kho Telegram với xác
  minh dung lượng + SHA-256, mà không đưa thông tin Telegram sang Windows.
  Thời gian phục vụ đi theo tiến trình `run` (API chỉ chạy khi pipeline chạy);
  có thể tách thành service riêng sau. Không thêm dependency, không mở
  listener công khai, không có bí mật trong repo/log/SQLite.

## D20. FloodWait không bao giờ làm cạn lượt thử; chờ ngắn chạy trong cùng tiến trình

- **Bối cảnh**: unit 4168 part gặp FloodWait của Telegram hai lần ngay sau khi
  triển khai bản đăng xen kẽ; mỗi lần tăng `attempts`, và lần thứ năm sẽ pause
  cả hàng đợi để can thiệp thủ công dù giới hạn tốc độ chỉ là tạm thời và bình
  thường ở unit cỡ này. edzbot cũ coi FloodWait là cooldown toàn cục và vẫn
  tiếp tục nhận việc.
- **Quyết định**: `TransientTransportError` có `retry_after` (FloodWait, file
  reference hết hạn) không bao giờ kích hoạt pause do `max_attempts`; nó thử
  lại với cooldown giới hạn `min(max(retry_after, 15 giây), backoff_max)`. Các
  lỗi tạm thời khác giữ chính sách 5 lượt. `run` còn ngủ tới khi `retry_wait`
  ngắn đến hạn (`--retry-wait-max`, mặc định 900 giây) rồi chạy tiếp trong
  cùng tiến trình, nhờ đó session reader và API kho EDZ vẫn phục vụ thay vì
  quay vòng qua entrypoint mỗi 60 giây.
- **Hệ quả**: giới hạn tốc độ thông thường không thể "đỗ" một unit lớn; người
  vận hành vẫn nhận cảnh báo `unit.retry_wait` sau ngưỡng cấu hình. Một lần
  gửi kẹt thật vẫn pause qua nhánh lỗi không phải FloodWait hoặc manual review.

## D21. Cảnh báo thử lại được giới hạn tần suất theo từng unit (mỗi cooldown một tin)

- **Bối cảnh**: D20 khiến FloodWait thử lại mà không pause; unit 4.168 part
  gặp 37 FloodWait và mỗi sự kiện sau ngưỡng (3) thành một tin Telegram riêng
  (`retry:<unit>:<event id>`), làm ngập nhóm điều khiển.
- **Quyết định**: cảnh báo `unit.retry_wait` vẫn theo `retry_threshold`, nhưng
  sau khi một unit đã có cảnh báo thử lại, các cảnh báo tiếp theo của unit đó
  bị chặn trong `EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S` (mặc định 3600 giây). Cảnh
  báo pause và manual-review không bị ảnh hưởng (khóa riêng). Mốc thời gian
  theo từng unit lưu trong `meta` (`notify.retry_alert_at:<unit>`) nên khởi
  động lại vẫn giữ cooldown.
- **Hệ quả**: tối đa một cảnh báo thử lại mỗi unit mỗi giờ; unit hết lượt thử
  vẫn nhận cảnh báo pause nghiêm trọng ngay lập tức.

## D22. Giải nén theo lô cho 7z solid

- **Bối cảnh**: `Festo.7z` (47.297 EDZ) là 7z solid một khối LZMA2. Đường D17
  giải nén từng EDZ bằng `7z x -so ... <member>`, nên mỗi lần gọi đều giải nén
  lại khối solid từ đầu (chi phí O(N²)). Đến 29/12/2026, `row:24` mới xong
  khoảng 35,7k origin sau gần 6 ngày và tốc độ tụt còn ~144 part/giờ dù 4 làn
  gửi đang rảnh.
- **Quyết định**: `7z l -slt` đọc thêm cờ `Solid = +` (và bỏ qua entry thư mục
  của p7zip 16.02 vốn không có trường `Folder`). Với 7z solid có EDZ lồng
  nhau, các origin còn lại được giải nén theo lô liên tiếp bằng một lệnh
  `7z x -y -spd -sccUTF-8 -o<dir> <archive> -- <members...>` vào `work/solid`;
  mỗi lô mặc định giới hạn 4 GiB dữ liệu giải nén, 20.000 member, 1 MiB argv
  và phải chừa 5 GiB trống đĩa. Từng EDZ trong lô đi qua đúng luồng D17
  (test/inspect/split/verify, ghi `output_parts`, đăng xen kẽ theo làn) và bị
  xóa ngay sau khi xử lý; thư mục lô bị xóa sau mỗi lô và trong `finally`.
  Ngoại lệ: khi `TransientTransportError` (ví dụ FloodWait lúc đăng) làm unit
  thử lại, thư mục lô được giữ lại; lần chạy tiếp kiểm tra kích thước từng EDZ
  còn thiếu và chỉ gọi `7z x` cho các member thiếu/sai kích thước, nên không
  phải giải nén lại khối solid mỗi lần Telegram bắt chờ. Kết quả `7z t` của
  archive nguồn được đánh dấu theo kích thước + mtime cạnh file nguồn, và batch
  gắn với stamp nguồn (`work/solid.stamp`); file nguồn thay đổi sẽ kiểm tra và
  giải nén lại toàn bộ. Origin đã `done/expanded/failed` vẫn được bỏ qua khi
  resume. Nếu giải nén lô lỗi không phải hạ tầng, ghi sự kiện
  `solid.batch_fallback`, xóa thư mục lô và quay lại giải nén từng member như
  cũ để hàng `Errors` theo từng origin không đổi; lỗi hạ tầng (`Tool not
  found:`, `timed out`) thành `TransientTransportError`. Thiếu file hoặc sai
  kích thước EDZ sau giải nén lô ghi lỗi corrupt cho riêng origin đó rồi tiếp
  tục. Sự kiện `solid.batch` ghi `reused`/`extracted`; khi không cần giải nén
  thêm, ghi `solid.batch_reused`. 7z không solid, hoặc khi tắt batching
  (`solid_batch_max_bytes=0`) hay không đủ ngân sách đĩa, giữ nguyên đường D17.
- **Hệ quả**: phần còn lại của `Festo.7z` (~0,9 GB / 11,6k EDZ) được giải nén
  một lần trong vài chục giây thay vì ~94 giờ; nút cổ chai chuyển sang xử lý
  và đăng 4 làn. Mỗi chu kỳ FloodWait chỉ còn xử lý/đăng phần ready rồi chờ
  `retry_after`, không giải nén lại ~0,86 GB và không chạy lại `7z t` toàn
  archive. Đánh đổi: đỉnh đĩa tạm tăng lên tối đa ~4 GiB mỗi lô (vẫn dưới ngân
  sách dự trữ 5 GiB), và một lỗi giải nén lô không phải hạ tầng sẽ rơi về
  đường từng member chậm như trước.
