# BÀN GIAO OUMIJIA M3 — TÀI LIỆU TIẾP QUẢN VÀ XỬ LÝ LỖI

**Mục đích:** Khi chuyển sang cuộc trò chuyện ChatGPT khác hoặc giao cho Agent khác, chỉ cần gửi link tài liệu này. Người tiếp quản có thể biết dự án đang ở đâu, lỗi nào đã gặp, cách kiểm tra và việc tiếp theo cần làm mà không phải hỏi lại toàn bộ lịch sử.

- Ngày chốt dữ liệu: **15/12/2026 (Asia/Bangkok)**.
- Đây là ảnh chụp trạng thái tại thời điểm kiểm tra, không phải cam kết trạng thái vẫn mới nhất. Trước khi sửa code phải kiểm tra lại HEAD và CI trực tiếp trên GitHub.
- Tài liệu kỹ thuật chi tiết tiếng Anh: [M3_CROSS_AGENT_HANDOVER_PLAYBOOK_V1.md](./M3_CROSS_AGENT_HANDOVER_PLAYBOOK_V1.md).

---

## 1. Đọc nhanh: dự án đang ở đâu?

OUMIJIA M3 gồm ba nhánh công việc:

| Agent | Nhiệm vụ | Repository | Branch |
|---|---|---|---|
| AGENT-01 | Windows CatalogClient / Offline Lease client | [Tool-Oumijia-EPLAN](https://github.com/wuwenhou/Tool-Oumijia-EPLAN) | `agent/m3-windows-catalog-client` |
| AGENT-02 | Backend License Server / device-key outbox | [oumijia-edz-python](https://github.com/wuwenhou/oumijia-edz-python) | `agent/m3-license-server-telegram-sync` |
| AGENT-03 | Cloudflare Worker / D1 / private R2 | [oumijia-edz-python](https://github.com/wuwenhou/oumijia-edz-python) | `agent/m3-cloudflare-d1-workers-r2` |

**Lưu ý quyền phụ trách:** AGENT-03 là phần việc ChatGPT đã trực tiếp đảm nhận trong chuỗi công việc trước. Khi mở cuộc trò chuyện ChatGPT mới, ChatGPT mới phải tiếp quản phần Worker của AGENT-03, không tự giao AGENT-03 cho một Agent bên ngoài.

### Commit và CI đã xác minh ở thời điểm chốt

| Agent | HEAD | Kết quả CI |
|---|---|---|
| AGENT-01 | [`030ebd9b2a0d38b6bca8297ddb84c754e2ced651`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/commit/030ebd9b2a0d38b6bca8297ddb84c754e2ced651) | [49548626417 — PASS](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49548626417) |
| AGENT-02 | [`7876ebe46192ad51ac9d5a4faf903aa6339da535`](https://github.com/wuwenhou/oumijia-edz-python/commit/7876ebe46192ad51ac9d5a4faf903aa6339da535) | [49556145144 — PASS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49556145144), 149 tests + 90 subtests |
| AGENT-03 | [`52bd7fd03f20104c2286732a09497d4b512a3245`](https://github.com/wuwenhou/oumijia-edz-python/commit/52bd7fd03f20104c2286732a09497d4b512a3245) | [49556154978 — FAIL](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49556154978), 226 PASS / 4 FAIL |

**Kết luận tại thời điểm bàn giao:** chưa sử dụng được M3 trong Tool thực tế. Backend CI xanh; Windows client có bộ test độc lập; Worker còn bốn lỗi ở download lifecycle. Chưa có kiểm thử HTTP thật Backend ↔ Worker, chưa tải EDZ qua R2 thật, chưa nối CatalogClient vào Tool runtime, chưa có MSI tích hợp M3.

---

## 2. Kiến trúc mục tiêu cần giữ đúng

### Luồng tải file EDZ trực tuyến

1. Tool Windows xác thực/activate và nhận session token.
2. Windows gọi API tạo download với idempotency key ổn định và client-version header.
3. Worker lấy metadata, SHA-256, dung lượng và object identity từ dữ liệu catalog đáng tin cậy trong D1.
4. Worker gọi License Server để reserve quota. **License Server là nguồn quyết định cuối cùng** cho license, thiết bị, quota và trạng thái reservation.
5. Worker cấp signed URL ngắn hạn của object private R2.
6. Windows tải trực tiếp từ R2 vào file `.part`, không tải byte lớn thông qua Worker/Ubuntu.
7. Windows kiểm tra đúng dung lượng và SHA-256 rồi mới commit. Hủy hoặc thất bại thì release reservation.

Không được biến Worker hoặc Ubuntu thành proxy chuyển tiếp các file EDZ lớn. Worker chỉ xử lý control-plane và cấp URL.

### Luồng đồng bộ device-key nội bộ

Backend tạo event từ session/device binding đã xác thực → ký HMAC trên raw request body → gọi Worker `POST /internal/v1/device-keys/events` → Worker kiểm tra và lưu D1 → trả ACK trong `data.acks` → Backend chỉ cập nhật checkpoint với ACK hợp lệ `APPLIED` hoặc `DUPLICATE`.

Đây là luồng nội bộ, tách biệt với API tải file khách hàng.

---

## 3. Hợp đồng device-key đã thống nhất

### Request

- Endpoint: `POST /internal/v1/device-keys/events`.
- Header KID: `X-OUMIJIA-Kid`, dùng để chọn secret trong keyring của Worker; KID **không** được đưa vào chuỗi canonical HMAC.
- Các header xác thực còn lại: `X-OUMIJIA-Timestamp`, `X-OUMIJIA-Nonce`, `X-OUMIJIA-Signature`.
- Body: `schema_version: 1`, mảng `events`.
- Mỗi event có đủ: `event_id`, `license_id`, `device_hash`, `action`, `public_key_hex`, `revision`.
- `license_id` phải được lấy từ binding đã xác thực ở Backend, không lấy từ trường do client tự gửi.
- Với `REVOKE`, `public_key_hex` bắt buộc là `null`.

### Công thức event_id

Worker tính identity từ đúng năm trường:

```json
{
  "license_id": "...",
  "device_hash": "...",
  "action": "ENROLL",
  "public_key_hex": "...",
  "revision": 1
}
```

Dùng shared canonical JSON, SHA-256 UTF-8, lấy 32 ký tự hex đầu và thêm tiền tố `dk_`. Không dùng ID giả như `dk_golden_0001`; không được bỏ `license_id`.

### Công thức HMAC

Chuỗi canonical là:

```text
UPPERCASE_METHOD + LF
raw path/query + LF
timestamp dạng số thập phân + LF
nonce + LF
SHA256_HEX của chính xác raw body bytes
```

UTF-8, không có LF ở cuối. HMAC-SHA256. Phải so sánh byte của raw body, không chỉ so sánh JSON sau khi parse.

### Golden vector hiện tại

Hai file được xác minh cùng blob SHA:

- Backend: `contracts/m3/device_key_outbox_hmac_v1.json`
- Worker: `cloudflare/edz-edge-worker/tests/fixtures/device_key_outbox_hmac_v1.json`
- Blob SHA: `9589b3256fca05b38e76ea84a66814ad3d08769a`

| Trường | Giá trị |
|---|---|
| event_id | `dk_10b0b90b8c734f9a8ef3d512a386c93c` |
| body SHA-256 | `f66df86ce4bd5db64845c24fca3cb71c07a381cfd9ae2fb860509d2e527ec593` |
| HMAC | `3fc5e5812614eecf34e913627be912b35c6d3941376091111769708932ec4fbb` |

Đây là khóa test công khai, tuyệt đối không dùng làm secret production. Khi cập nhật vector phải cập nhật cả Backend và Worker, xác minh byte/hash trùng nhau rồi chạy CI của cả hai nhánh.

### Quy tắc ACK

- Chỉ đọc ACK tại `response.data.acks`, không đọc `response.acks`.
- Chỉ ACK hợp lệ `APPLIED` hoặc `DUPLICATE`, đúng `ack_event_id`, mới được tiến checkpoint.
- `CONFLICT`, thiếu ACK, ACK sai ID, status lạ, body lỗi hoặc HMAC sai: không tiến checkpoint; xử lý retry/backoff có giới hạn hoặc quarantine.

---

## 4. Lỗi đang tồn tại ở Worker cần xử lý trước

CI lỗi: [Actions 49556154978](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49556154978).

Có 4 test lỗi trong `cloudflare/edz-edge-worker/tests/download-lifecycle-candidate.test.ts`. Device-key E2E 8/8 và các test cross-language HMAC đã chạy qua.

### Lỗi 1 — TTL kỳ vọng 89 giây nhưng nhận 90 giây

Nguyên nhân đã xác định ở test: Fake License Server tạo `expires_at` bằng `Date.now()`, còn dependency dùng `nowSeconds/nowIso` cố định được lấy sớm hơn. Hai đồng hồ lệch nhau nên thời gian còn lại bị trôi.

**Cách xử lý:** inject cùng một clock vào FakeLicenseServer và Worker dependencies. Tạo expiry từ cùng một thời điểm. Giữ nguyên yêu cầu bảo mật: signed URL phải hết hạn sớm hơn reservation; không hạ guard production chỉ để làm test xanh.

### Lỗi 2, 3, 4 — lỗi signed URL thoát khỏi try/catch

Các trường hợp:
- Signed URL sai R2 host: phải trả HTTP 502, mã `R2_URL_POLICY`.
- Signer lỗi cấu hình/hạ tầng: phải trả HTTP 503, mã `R2_SIGNING_UNAVAILABLE`, retryable.
- Signer chủ động trả `null`: mới được hiểu là defer URL và trả HTTP 202, trạng thái `RESERVED`, `url: null`.

**Nguyên nhân source đã phát hiện:** trong `handleDownloadLifecycleCandidate()`, nhánh create và GET/refresh gọi `issueUrl()` mà chưa `await` bên trong try/catch. Promise reject có thể thoát khỏi catch.

**Cách sửa tối thiểu dự kiến:** đổi các nhánh liên quan thành `return await issueUrl(...)` để catch ánh xạ `LicenseServerError` thành response JSON chuẩn. Kiểm tra cả create và GET. Không biến lỗi signer thành 202.

### File cần mở

- `cloudflare/edz-edge-worker/src/downloads/lifecycle.ts`
- `cloudflare/edz-edge-worker/tests/download-lifecycle-candidate.test.ts`
- `cloudflare/edz-edge-worker/src/index.ts`

Sau sửa phải chạy full Worker suite, TypeScript, migration-copy verification, migrations 0001–0006 trên Miniflare D1 và snapshot write-barrier. Chỉ được báo PASS khi Actions chạy trên đúng HEAD mới nhất thành công.

---

## 5. Download API: phần đã có và phần chưa được phép kết luận

Candidate handler nằm ở `src/downloads/lifecycle.ts`, dự kiến có:

| Method | Route | Chức năng |
|---|---|---|
| POST | `/api/v1/downloads` | Tạo hoặc replay reservation và cấp URL |
| GET | `/api/v1/downloads/{download_id}` | Refresh URL trên cùng reservation |
| POST | `/api/v1/downloads/{download_id}/commit` | Commit sau khi xác minh hash và size |
| DELETE | `/api/v1/downloads/{download_id}` | Release/cancel |

**Tại snapshot này các route trên chưa được đăng ký trong `src/index.ts`. Không được nói API đã chạy.**

Các quyết định còn mở từ ma trận của AGENT-01:

1. Quota: Worker hiện map `QUOTA_EXHAUSTED` thành HTTP 429 `LIMIT_REACHED`; cần Owner/Backend/Windows chốt status và error code cuối cùng.
2. Commit lặp lại: Windows đề xuất idempotency theo `(download_id, sha256, size)`, trả lại cùng trạng thái nếu payload giống nhau.
3. Commit sau release/expiry: không được trừ quota, cần chốt terminal error.
4. Release sau commit: đề xuất no-op và trả trạng thái COMMITTED.
5. Race commit/release: chỉ đúng một terminal state thắng, phải đảm bảo atomic tại License Server/database.
6. HTTP 202 defer URL: Windows đã ACK; không tải R2 khi chưa có URL và phải GET lại bằng cùng `download_id`.

Không tự đổi status/error code để làm test pass. Phải cập nhật ma trận hợp đồng và có xác nhận các bên.

---

## 6. Bảng tra lỗi thường gặp

| Triệu chứng | Kiểm tra đầu tiên | Cách xử lý |
|---|---|---|
| HMAC mismatch | Hai golden vector, raw body, Backend signer, Worker internal HMAC | So sánh SHA-256 của raw body, canonical string, timestamp, nonce, path, KID và key; kiểm tra LF cuối. |
| Worker trả CONFLICT | Backend event ID và Worker `eventIdMatches` | Xác nhận cả hai cùng đưa `license_id` vào canonical identity; kiểm tra action, public key và revision. |
| Backend tiến checkpoint khi không đủ ACK | Backend outbox sender | Chỉ tiến khi ACK đúng ID và trạng thái APPLIED/DUPLICATE. |
| REVOKE bị từ chối | Event constructor và Worker parser | `public_key_hex` phải là JSON null, không phải chuỗi rỗng. |
| CLIENT_VERSION_REQUIRED / INVALID_CLIENT_VERSION | Windows CatalogClient options/header | Gửi `X-OUMIJIA-Catalog-Client-Version` dạng bốn phần `MAJOR.MINOR.PATCH.BUILD`; M1 không chấp nhận dạng ba phần. |
| R2_URL_POLICY / signer lỗi bị throw | `issueUrl()` và các call site trong lifecycle handler | Await Promise trong try/catch, ánh xạ lỗi về JSON envelope. |
| Signed URL dài hơn reservation | Clock và logic TTL | Dùng một injected clock; URL expiry phải nhỏ hơn reservation expiry. |
| GET refresh trừ quota lần nữa | License Server reserve idempotency | Dùng lại cùng idempotency key và reservation ID; xác minh ở Backend, không chỉ mock. |
| Commit lặp làm trừ quota hai lần | Transaction reservation của License Server | Enforce idempotency atomic; replay commit đúng hash/size trả cùng kết quả. |
| Offline route chỉ chạy local | `APP_ENV` và `OFFLINE_LEASE_LOCAL_ENABLED` | Đây là proxy thử nghiệm local-only, không phải kiến trúc production. |
| Download candidate trả 404 | `src/index.ts` | Route chưa đăng ký; đây là trạng thái chủ ý cho tới khi contract được chốt. |
| CI cũ xanh nhưng nhánh hiện tại lỗi | Remote HEAD và Actions commit SHA | Chỉ tính CI của đúng SHA hiện tại. Không suy luận từ lần chạy trước. |

---

## 7. Quy trình bàn giao bắt buộc

Trước khi sửa lỗi:

1. Đọc Issue #5 và #7 của Backend, Issue #9 của Windows.
2. Lấy remote HEAD thật của ba branch.
3. Lấy Actions theo đúng commit SHA, đúng event push.
4. Nếu fail, tải log job và xác định test/step lỗi đầu tiên.
5. Đọc source và test tại đúng branch HEAD trước khi đề xuất sửa.
6. Chỉ sửa branch của workstream đang phụ trách, commit fast-forward, không force-push.
7. Sau push, xác minh remote HEAD lại và kiểm tra Actions exact-head.
8. Cập nhật GitHub Issue kèm SHA đầy đủ, CI URL, tổng PASS/FAIL, nội dung chưa test và việc tiếp theo.

### Mẫu báo cáo Agent

```markdown
## [AGENT-0X][WORKSTREAM] Kết quả

- Repository:
- Branch:
- HEAD trước:
- HEAD mới:
- Đã xác minh remote HEAD:
- CI URL (đúng HEAD mới):
- Kết quả test PASS/FAIL:
- File đã thay đổi:
- Ảnh hưởng API/contract:
- Ảnh hưởng bảo mật/dữ liệu:
- Production impact: NONE (trừ khi Owner phê duyệt rõ):
- Những nội dung chưa kiểm thử:
- Blocker còn lại:
- Việc tiếp theo / Agent nhận việc:
```

---

## 8. Quy tắc an toàn — không được bỏ qua

- Không merge vào `main` nếu chưa có Owner phê duyệt.
- Không deploy Cloudflare, không áp migration vào D1 production, không thay đổi R2 production, DNS, route hoặc customer traffic.
- Không dùng hoặc đưa secret production, License Key thật, thông tin khách hàng vào test/issue/commit.
- Chỉ dùng dữ liệu giả, SQLite và Miniflare local cho giai đoạn này.
- Không bật Offline Lease stream proxy trong production.
- Không chuyển byte EDZ lớn qua Worker/Ubuntu; phải theo thiết kế direct private R2.
- Không thay đổi Tool production runtime, csproj, MSI/installer, EPLAN settings hoặc release channel nếu chưa được Owner phê duyệt.
- Không tuyên bố dùng được chỉ vì unit test xanh; phải có kiểm thử liên kết và acceptance test đầu-cuối.
- Có xung đột chính sách giữa “fail closed” của License Server và Offline Lease §14.4. Owner phải quyết định bằng văn bản; Agent không tự chọn một bên.

---

## 9. Prompt tiếng Việt để mở cuộc trò chuyện mới

Sao chép nguyên đoạn dưới đây và gửi kèm link tài liệu:

```text
Bạn đang tiếp quản dự án OUMIJIA M3. Hãy đọc toàn bộ tài liệu bàn giao:
https://github.com/wuwenhou/oumijia-edz-python/blob/docs/m3-cross-agent-handover/docs/handover/BAN_GIAO_OUMIJIA_M3_VI.md

Không yêu cầu tôi kể lại lịch sử dự án. Tài liệu là snapshot tại 15/12/2026, vì vậy trước tiên phải kiểm tra lại trạng thái mới nhất trên GitHub.

Việc phải làm:
1. Kiểm tra remote HEAD của cả ba branch AGENT-01, AGENT-02, AGENT-03.
2. Kiểm tra GitHub Actions theo đúng commit SHA mới nhất của từng branch; nếu fail thì đọc log job.
3. Đọc comment mới nhất tại Backend Issue #5, #7 và Windows Issue #9.
4. AGENT-03 là phần Worker do ChatGPT phụ trách; không tự giao phần này cho Agent ngoài.
5. Bắt đầu từ bốn lỗi Worker download lifecycle trong mục 4 của tài liệu. Đọc lại source/test hiện tại trước khi sửa; không áp dụng máy móc hướng sửa nếu code đã đổi.
6. Sửa trên đúng branch, commit fast-forward, không force-push. Chạy full tests, typecheck, migrations Miniflare và snapshot write-barrier.
7. Xác minh remote HEAD và CI exact-head. Đăng báo cáo lên GitHub Issue #7 với SHA đầy đủ, URL CI và PASS/FAIL.
8. Sau khi Worker xanh, tiếp tục kiểm thử HTTP thật Backend ↔ Worker trong môi trường non-production; chốt quota/commit/release contract; sau đó mới xem xét đăng ký customer routes và nối Windows CatalogClient vào Tool runtime.

Giới hạn bắt buộc:
- Không merge main, không deploy production, không thay đổi D1/R2 production.
- Không dùng secret, License Key hoặc dữ liệu khách hàng thật.
- Không sửa Tool runtime, MSI, EPLAN settings hoặc release nếu chưa có Owner phê duyệt.
- Không nói dự án đã dùng được nếu chỉ có mock/local tests.
- GitHub là nơi lưu code và bàn giao chính thức. Mỗi kết quả phải có link, branch, commit SHA và CI tương ứng.
- Nếu có điểm chưa rõ, hãy kiểm tra repository/issue/source trước; không hỏi lại thông tin đã có trong tài liệu.
```

---

## 10. Điều kiện được xác nhận “dùng được”

Chỉ xác nhận M3 sẵn sàng khi có bằng chứng cho tất cả các cổng phù hợp:

- [ ] CI exact-head xanh trên cả ba branch.
- [ ] Device-key event ID và HMAC Backend/Worker qua golden tests chung.
- [ ] Backend gửi HTTP thật tới Worker trong môi trường non-production.
- [ ] Customer download API được đăng ký sau khi contract và error mapping được chốt.
- [ ] Reserve/commit/release/expiry/race atomic và idempotent ở License Server.
- [ ] Signed URL private R2 hoạt động trong môi trường kiểm thử; Windows tải .part, xác minh SHA-256 + size.
- [ ] D1 mirror đồng bộ đúng với License Server authority.
- [ ] CatalogClient đã nối vào Tool runtime với client version/compatibility matrix đã duyệt.
- [ ] Chính sách Offline Lease khi Ubuntu mất kết nối được Owner chốt.
- [ ] Acceptance test đầu-cuối: activate → catalog → reserve → tải R2 → xác minh → commit/quota → cancel/release.
- [ ] MSI được kiểm tra trên Windows/EPLAN sạch, có nâng cấp và rollback.
- [ ] Owner phê duyệt rõ mọi hành động release/deploy/production.

Cho tới khi các mục này có bằng chứng, trạng thái phải ghi là **đang phát triển / ứng viên tích hợp**, không phải production-ready.


---

## 11. Cập nhật tiến độ tiếp quản — 15/12/2026 (bổ sung sau snapshot ban đầu)

Đây là bản cập nhật mới hơn so với bảng commit ở đầu tài liệu. Khi tiếp tục, vẫn phải kiểm tra lại HEAD và CI.

### HEAD/CI đã xác minh

| Agent | Branch HEAD mới | CI đúng HEAD | Kết quả |
|---|---|---|---|
| AGENT-01 Windows | `030ebd9b2a0d38b6bca8297ddb84c754e2ced651` | [49548626417](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49548626417) | PASS |
| AGENT-02 Backend | `e40f80dbac484553abf7dc6265176df1c50998b2` | [49560305846](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49560305846) | 150 tests + 90 subtests PASS |
| AGENT-03 Worker | `128fa05c89f48c61d07f00b6171aeba980480963` | [49564958594](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49564958594) | 29/29 test files, 238/238 tests PASS |

### Worker hiện đã làm được trong môi trường kiểm thử

- Device-key event ID/HMAC fixture Backend và Worker thống nhất; event ID có trusted `license_id`.
- Worker xử lý đúng `NOT_FOUND`, `NOT_DOWNLOADABLE`, `CACHE_PENDING`; không reserve quota khi version chưa sẵn sàng.
- Signed URL issuance và lỗi signer có response/error mapping; test clock thống nhất.
- D1 mirror được reconcile khi License Server cho biết reservation `COMMITTED`, `RELEASED` hoặc `EXPIRED`.
- Worker đã nối customer download candidate qua `worker.fetch`, nhưng **chỉ local-only**: phải có cả `APP_ENV=local` và `CUSTOMER_DOWNLOADS_LOCAL_ENABLED=true`. Production hoặc chỉ bật feature flag sẽ nhận 503 `CANDIDATE_ROUTE_DISABLED`.
- Compatibility matrix hiện mặc định deny: phải cấu hình `SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON` với danh sách canonical `MAJOR.MINOR.PATCH.BUILD`; thiếu danh sách trả 503 `CLIENT_VERSION_POLICY_NOT_CONFIGURED`.
- CORS allow-methods đã có DELETE cho release.

### Kiểm thử HTTP thật Backend ↔ Worker

CI Worker dùng pinned Backend commit `e40f80dbac484553abf7dc6265176df1c50998b2`, chạy License Server Python thật với SQLite tạm và TCP localhost; Worker gọi qua HTTP gateway/HMAC thực, không mock HTTP response Backend.

Đã kiểm tra:
1. Reserve → download ID ổn định.
2. Replay cùng idempotency key → cùng reservation, không tạo quota reservation thứ hai.
3. GET refresh → cùng download ID.
4. Commit đúng SHA-256/size và replay commit.
5. Release, release replay, commit sau release.
6. Commit-vs-release race qua Worker HTTP gateway; đúng một terminal state thắng.
7. Quota limit và `LIMIT_REACHED`.
8. Worker router local-only guard; production flag riêng lẻ không bật route.
9. Thiếu client-version allow-list bị fail-closed.

Đây là **local HTTP integration**, không phải Cloudflare deployment. Signed URL được tạo/kiểm tra bằng credentials R2 giả; **chưa tải object R2 thật**, chưa kiểm tra Range/Resume với bucket thật.

### Quyết định còn cần Owner

- Đề xuất API freeze (quota 429 `LIMIT_REACHED`, commit replay idempotent, commit sau RELEASED 409 `RESERVATION_NOT_ACTIVE`, commit sau EXPIRED 410 `RESERVATION_EXPIRED`, release sau COMMITTED trả 200 COMMITTED no-op) nằm tại [Backend Issue #5 comment 7738412280](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7738412280). Chưa coi là API freeze cho tới khi Owner/AGENT-01/02 ACK.
- Backend hiện trả 409 `CANNOT_RELEASE_COMMITTED`; Windows đề xuất release sau commit là no-op 200. Cần Owner quyết định.
- AGENT-01 được giao bổ sung bounded polling cho `202 RESERVED` trên [Windows Issue #9 comment 7738525334](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/issues/9#issuecomment-7738525334). Tại thời điểm cập nhật chưa có commit mới cho poller.
- Chưa có R2 bucket non-production để test tải object thật; chưa có Worker production binding, chưa merge/deploy.
- Chưa tích hợp CatalogClient vào Tool runtime, chưa tạo MSI tích hợp M3, chưa EPLAN acceptance test.

**Việc tiếp theo:** (1) nhận Owner + Agent01/02 ACK cho item 4; (2) hoàn tất Windows 202 poller; (3) chạy controlled real R2 object/Range test trong non-production; (4) sau phê duyệt mới xem xét bật customer route và nối Tool runtime; (5) build/test MSI. Không bỏ qua bất kỳ bước change-control nào.


---

## 12. Kiểm thử R2 thật trong non-production — đã chuẩn bị workflow, chưa chạy

Workflow riêng chỉ chạy thủ công:
[.github/workflows/m3-r2-nonprod-e2e.yml](https://github.com/wuwenhou/oumijia-edz-python/blob/agent/m3-cloudflare-d1-workers-r2/.github/workflows/m3-r2-nonprod-e2e.yml)

- Chỉ chạy bằng GitHub Actions workflow_dispatch.
- Người vận hành phải xác nhận input confirm_nonproduction_bucket=true.
- Bucket bắt buộc có tên bắt đầu bằng oumijia-m3-nonprod-.
- Test tạo object giả, presign PUT, tải bằng GET, thử Range partial/resume, kiểm tra byte + SHA-256 rồi ký DELETE và xóa object.
- Không deploy Worker, không chạy migration D1, không dùng production D1/R2.

GitHub Actions Secrets cần Owner cấu hình (không gửi secret trong chat, không ghi secret vào repo):

| Secret | Nội dung |
|---|---|
| OUMIJIA_M3_R2_NONPROD_ACCOUNT_ID | R2 account ID |
| OUMIJIA_M3_R2_NONPROD_BUCKET_NAME | Bucket dedicated có prefix oumijia-m3-nonprod- |
| OUMIJIA_M3_R2_NONPROD_ACCESS_KEY_ID | S3 access key chỉ dành cho bucket non-production |
| OUMIJIA_M3_R2_NONPROD_SECRET_ACCESS_KEY | S3 secret tương ứng |

**Chưa có secret/bucket được cấu hình và workflow thủ công chưa chạy.** CI thường chỉ xác minh TypeScript và ghi nhận 1 test R2 skipped.

### Cập nhật Worker mới nhất sau khi chuẩn bị R2 E2E

- Worker HEAD: d891b6c9c99e4cb3d15569f4315ed30ad3a59098.
- Exact-head CI: [49566357147 PASS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49566357147).
- 29/30 test files PASS; 238/239 tests PASS; 1 R2 non-production test skipped do thiếu credentials.
- TypeScript, migration-copy, Miniflare D1 migrations 0001–0006, M1 schema gate, snapshot write-barrier PASS.
- Backend↔Worker local HTTP integration vẫn PASS.

Việc tiếp theo để đóng cổng R2: Owner tạo dedicated non-production bucket + 4 GitHub secrets nêu trên, sau đó chạy manual workflow và gửi lại link run. Không chạy workflow với bucket production.


---

## 13. Cập nhật mới — Windows poller PASS, Worker body-limit PASS, catalog snapshot vẫn bị chặn

**Dữ liệu xác minh mới nhất: 15/12/2026.** Phần này supersede các snapshot cũ khi có khác biệt.

### Remote HEAD và CI

| Workstream | Branch HEAD | Exact-head CI | Kết quả |
|---|---|---|---|
| AGENT-01 Windows | `d3875efc60a3c944f071a4b396721225d34e3565` | [49575962127 PASS](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49575962127) | **155/155 PASS**, net48 x64 |
| AGENT-02 Backend | `e40f80dbac484553abf7dc6265176df1c50998b2` | [49560305846 PASS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49560305846) | 150 tests + 90 subtests |
| AGENT-03 Worker | `9f175b3ac217c492c9748d3118feedf8309fe427` | [49575861365 PASS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49575861365) | **29/30 files; 242 PASS, 1 skipped** |

Windows poller:
- D-34 repeated GET after 202 RESERVED; same download_id/idempotency/hash/size; exactly one create POST.
- D-35 timeout; D-36 cancellation; D-37 reservation expiry.
- D-38 COMMITTED terminal; D-39 RELEASED terminal.
- D-40 missing URL; D-41 missing URL expiry.
- D-42 maximum GET attempts; D-43 Worker HTTP 410 RESERVATION_EXPIRED.
- D-32 verifies client-version header on activation when configured.
- Total harness: 155 PASS, 0 FAIL, 0 SKIP.

Worker:
- Create body >2 KiB and commit body >1 KiB are rejected with 413 based on actual streamed bytes even without Content-Length; no reserve/commit call is invoked.
- Local Backend HTTP activation/reservation/commit/release/race integration remains green.
- One skipped test is the manual real R2 non-production object/Range transfer test because dedicated R2 credentials are not configured.

### Blocker xác nhận: Worker chưa thể phục vụ initial catalogue snapshot

Windows `HttpSnapshotTransport` cần:
- `GET /api/v1/catalog/snapshot/latest`: exact schema-v3 manifest bytes (base64) + out-of-band SHA-256.
- `GET /api/v1/catalog/snapshot/shards/{payload_ref}`: signed storage URL + expiry + digest/size + required headers.

Worker has candidate snapshot handlers/resolver, but `src/index.ts` still returns 503 `SESSION_AUTH_NOT_CONFIGURED` for all `/api/v1/catalog/*` paths. The candidates are not registered.

Accepted M1 migration `0001_catalog_m1.sql` does not contain:
- `catalog_snapshots.generation` (positive monotonic generation).
- `catalog_snapshot_shards.payload_ref` (opaque `pr1_` reference).

The D1 resolver candidate explicitly queries both missing fields. Do not synthesize generation or derive public payload_ref from private R2 object keys. A proper additive schema-v3 migration must also extend snapshot immutability/build-lock/state-machine guards and define treatment of any legacy READY rows.

Owner decision requested at [Issue #5 comment 7740304487](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7740304487):
1. APPROVE V3 ADDITIVE MIGRATION (local Miniflare tests only, no deployment).
2. CHANGE REQUIRED (Owner specifies backfill/retirement/identity rules).
3. KEEP SNAPSHOT ROUTES DISABLED and choose an alternate approved bootstrap.

### Remaining gates
1. Owner freezes public reservation item 4 (quota/commit/release): [Issue #5 proposal 7738412280](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7738412280).
2. Owner decides additive schema v3 (generation + payload_ref): [Issue #5 comment 7740304487](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7740304487).
3. Owner provisions a dedicated `oumijia-m3-nonprod-` R2 bucket and four Actions secrets; then manually runs the real R2 PUT/GET/Range/SHA/cleanup workflow. No credentials currently configured.
4. After schema/API decisions: wire snapshot routes local-only and verify Windows HttpSnapshotTransport against Worker HTTP and non-production R2.
5. Only after those gates and separate approval: integrate CatalogClient into Tool runtime, build MSI and perform clean Windows/EPLAN acceptance.

Until then, M3 is an integration candidate, not a usable installed Tool service.
