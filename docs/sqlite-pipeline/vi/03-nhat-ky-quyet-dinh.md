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
