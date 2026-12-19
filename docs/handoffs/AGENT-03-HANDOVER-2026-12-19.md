# TÀI LIỆU BÀN GIAO AGENT-03

**Dự án:** OUMIJIA EDZ / M3 Catalog - License Server - Worker - Windows EPLAN Tool  
**Ngày chốt trạng thái:** 19/12/2026  
**Vai trò tiếp nhận:** AGENT-03 successor (tiếp quản Worker / Cloudflare / D1 / R2 và tích hợp liên agent)  
**Mức độ:** Engineering handover - candidate / chưa được phép production

---

## 1. Mục tiêu bàn giao

Tài liệu này chuyển giao phần việc AGENT-03 đã thực hiện và các đầu việc cần tiếp tục. Agent nhận bàn giao phải tiếp tục từ đúng branch/commit đã có, không dựng lại implementation, không tự ý thay đổi contract đã được Owner phê duyệt, và không đẩy bất kỳ candidate nào lên production.

AGENT-03 phụ trách Worker, Cloudflare/D1/R2 integration, giao tiếp Worker ↔ Python License Server (AGENT-02), đồng bộ hợp đồng và phối hợp với Windows runtime (AGENT-01). Mục tiêu cuối là có thể chứng minh luồng:

`Windows Tool -> Worker -> Python License Server -> reservation/quota -> R2 direct transfer -> SHA/size verification -> commit/release`

Đồng thời, snapshot catalogue phải có thể được tạo, xác minh, publish và tải về một cách nhất quán. Hiện tại mới hoàn thành một phần kiểm thử local; chưa có nghiệm thu toàn tuyến trên EPLAN thật hoặc R2 non-production thật.

## 2. Trạng thái GitHub đã đối chiếu

Dưới đây là trạng thái kiểm tra ngày 19/12/2026. GitHub hiện không cho thấy commit mới sau đợt bàn giao 17/12/2026; phải kiểm tra lại trước khi bắt đầu commit tiếp theo.

| Thành phần | Repository / branch | HEAD đã xác minh | Trạng thái |
|---|---|---|---|
| Worker lifecycle (AGENT-03) | `wuwenhou/oumijia-edz-python` / `agent/m3-worker-snapshot-integration` | `44d1e414c8e3b70e5a3bb2cf55808eb506b2af49` | PR #14 draft/open, CI exact-head SUCCESS |
| Snapshot v3 (AGENT-03) | `wuwenhou/oumijia-edz-python` / `agent/m3-worker-snapshot-v3-bootstrap` | `940e44e428eefe681f4f3868d36bd4663119c24f` | PR #12 draft/open |
| Activation → snapshot local E2E (AGENT-03) | `wuwenhou/oumijia-edz-python` / `agent/m3-worker-activation-snapshot-e2e` | `c483ff373246bf808c2fceb5681b193cf9894278` | PR #15 draft/open; base là branch Worker lifecycle |
| Backend reservation (AGENT-02) | `wuwenhou/oumijia-edz-python` / `agent/m3-backend-reservation-contract` | `08002f01cfdfb793df394dfc8f1dccfeecdf2692` | Commit candidate được Worker pin làm dependency test |
| Windows runtime (AGENT-01) | `wuwenhou/Tool-Oumijia-EPLAN` / `agent/m3-windows-runtime-adapter-harness` | `491bee0960a1a0be7862e9a18d7d5f63828159b3` | PR #10 draft/open; follow-up fixture/quota details chưa có phản hồi mới tại thời điểm kiểm tra |
| Engineering ledger | `wuwenhou/oumijia-edz-python` / `ops/engineering-change-ledger` | `a1a79b4d6c065d7b303d3730a5d6abb883bb406c` | PR #11 open, chưa merge |

### Các liên kết chính

- Worker PR #14: https://github.com/wuwenhou/oumijia-edz-python/pull/14
- Snapshot v3 PR #12: https://github.com/wuwenhou/oumijia-edz-python/pull/12
- Activation/snapshot E2E PR #15: https://github.com/wuwenhou/oumijia-edz-python/pull/15
- Backend Owner decision, Issue #5 comment 7770508507: https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7770508507
- Worker coordination Issue #10: https://github.com/wuwenhou/oumijia-edz-python/issues/10
- Tool Windows Issue #9: https://github.com/wuwenhou/Tool-Oumijia-EPLAN/issues/9
- Windows PR #10: https://github.com/wuwenhou/Tool-Oumijia-EPLAN/pull/10
- Shared ledger PR #11: https://github.com/wuwenhou/oumijia-edz-python/pull/11

## 3. Exact-head CI và bằng chứng

**Worker exact-head Actions:** run `49941965610` trên SHA `44d1e414c8e3b70e5a3bb2cf55808eb506b2af49` - SUCCESS.  
Link: https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49941965610

Kết quả đọc từ job log:

- 30 test files passed.
- 250 tests passed.
- 1 test skipped trên tổng số 251 test.
- TypeScript typecheck và Vitest trong `npm run check`: PASS.
- Python Backend checkout tại chính xác SHA `08002f0` và xác minh hai shared fixture: PASS.
- Worker ↔ Python License Server local HTTP integration: PASS.
- Local Miniflare D1 migrations: PASS.
- Snapshot v3 schema gate: PASS.
- Snapshot write barrier và internal nonce uniqueness/expiry conformance: PASS.

**Test bị skip:** `tests/r2-nonprod-object-e2e.test.ts` là bài kiểm thử opt-in cho object transfer thật (PUT/GET/Range/SHA/cleanup). Chưa có R2 non-production bucket/credentials đã được cấp và xác nhận. Không được diễn giải test skip thành R2 E2E PASS.

**CI lỗi trung gian đã được khắc phục:** run `49941667100` trên SHA `16f9e61` fail TypeScript vì interface Worker đã thêm `get()` nhưng fake License Server trong test chưa implement method đó. Fake adapter và assertion đã được sửa ở commit `da5c8f8`; exact-head run `44d1e414` đã PASS. Không còn lỗi typecheck đó trên HEAD hiện tại.

## 4. Những công việc AGENT-03 đã hoàn thành

### 4.1 Pin Backend đúng commit và tiêu thụ fixture nguồn

File workflow `.github/workflows/m3-cloudflare-worker.yml` hiện checkout Backend bằng exact SHA:

`08002f01cfdfb793df394dfc8f1dccfeecdf2692`

Workflow kiểm tra tồn tại hai file:

- `contracts/m3/reservation_lifecycle_v1.json`
- `contracts/m3/activation_session_v1.json`

Workflow bật flag test-only `OUMIJIA_BACKEND_COMMITTED_RELEASE_V1=true`. Integration test đọc fixture từ checkout Backend thực tế thay vì tự chép hoặc tái tạo dữ liệu. Test kiểm tra 11 lifecycle vector, HTTP code mapping, session token audience/claims/TTL và public activation DTO.

### 4.2 Worker ↔ Python License Server local HTTP integration

`tests/license-server-http-integration.test.ts` khởi chạy Python License Server từ Backend checkout bằng fixture local, database tạm và dữ liệu test tổng hợp. Luồng test bao gồm:

1. License Key activation qua Worker route.
2. Worker ký internal HMAC request sang Python License Server.
3. Worker nhận session token và kiểm tra các thuộc tính public DTO.
4. Reserve download với expected SHA/size.
5. Poll trạng thái reservation.
6. Commit chính xác SHA/size.
7. Release sau COMMITTED phải trả terminal state COMMITTED, không refund hoặc downgrade.
8. Quota exhaustion trả HTTP 429 `LIMIT_REACHED`.

Đây là HTTP thật giữa Worker code và Python server local, nhưng dữ liệu/credential đều synthetic; không phải hệ thống production hoặc Cloudflare Worker đã deploy.

### 4.3 Sửa mất quota details

Đã phát hiện Backend trả `LIMIT_REACHED` kèm object `details` ở cấp response, nhưng Worker trước đó chỉ đọc `error.code`. Worker đã được sửa để validate và forward các trường:

- `retry_after` (giây đến kỳ quota kế tiếp)
- `period_end`
- `committed`
- `live`
- `limit`

Worker public response đặt các trường này tại `error.details`. HTTP integration test kiểm tra đủ năm trường, không chỉ status 429/code. `LIMIT_REACHED` phải tiếp tục là lỗi quota riêng, không được ánh xạ thành invalid License Key.

### 4.4 Sửa deferred polling dùng sai HTTP method

Backend contract định nghĩa poll bằng:

`GET /internal/v1/reservations/{download_id}`

Worker hiện:

- Ký HMAC trên GET request với body rỗng.
- Gửi session token qua `X-OUMIJIA-Session-Token`.
- Dùng cùng `download_id` (alias của `reservation_id`).
- Không gửi session token trong URL/query.
- Không replay POST reserve để thay thế GET poll.

Test adapter kiểm tra GET count tăng, reserve count không tăng và token đúng header argument.

### 4.5 Reconcile terminal state trước khi tin D1 mirror

D1 là mirror/trạng thái phục vụ Worker, còn Backend là authority cho reservation terminal state. Worker đã sửa GET path để hỏi Backend và reconcile trước khi dùng `expires_at` có thể stale ở D1. Điều này xử lý tình huống Backend đã COMMITTED nhưng Worker mất response; D1 vẫn báo hết hạn.

Đã thêm regression test: D1 expiry được đặt về ngày quá khứ, Backend fake state là COMMITTED; GET vẫn phải nhận COMMITTED, giữ committed SHA/size. Không tạo reservation mới và không downgrade file đã commit.

### 4.6 Worker snapshot / D1 write barrier

PR #12 giữ snapshot v3 và migration additive. CI exact-head kiểm tra schema v3 (generation, opaque `payload_ref`) và local D1 write barrier. Khi snapshot build lease còn hiệu lực, catalogue write bị chặn; sau lease expiry, write được cho phép lại. Trigger/fence/nonce tests chạy local, không thao tác production D1.

### 4.7 Activation → snapshot route candidate

PR #15 bổ sung Worker entrypoint local test nối activation với snapshot manifest và shard authorization. Test dùng fake Backend/D1 và signer local; không phải live Backend/R2 hoặc customer activation. Giữ PR này riêng nếu còn cần review thứ tự parent/child branch.

## 5. Contract, policy và các giới hạn không được tự ý đổi

### 5.1 Owner-approved lifecycle behavior

Nguồn: Backend Issue #5 comment `7770508507`.

| Trường hợp | Kết quả bắt buộc |
|---|---|
| Hết quota | HTTP 429 `LIMIT_REACHED`; `retry_after` nếu Backend tính được |
| Commit replay cùng SHA/size | HTTP 200, state COMMITTED, không charge lần hai |
| Commit sau COMMITTED nhưng SHA/size khác | HTTP 409 `COMMIT_CONFLICT` |
| Commit sau RELEASED | HTTP 409 `RESERVATION_NOT_ACTIVE` |
| Commit sau EXPIRED | HTTP 410 `RESERVATION_EXPIRED` |
| Release sau COMMITTED | HTTP 200, trả DTO COMMITTED cũ; no-op, không refund, không đổi state |
| Release replay | Trả đúng persisted terminal DTO, không charge thêm |
| Commit-vs-release race | Chỉ một terminal winner; chỉ charge nếu COMMITTED thắng |
| URL deferred | HTTP 202, `state=RESERVED`, `url=null`; poll GET cùng `download_id` |

Chỉ hành vi release-after-COMMITTED là quyết định Owner được nêu rõ là Option A. Không tự suy diễn quota thương mại, numeric FREE/VIP tier, quota window, device rebinding, key issuance, token revocation hay toàn bộ public API freeze.

### 5.2 Default-deny / version gate

- Windows `CatalogClientVersion` phải giữ `UNASSIGNED` cho tới khi Owner chấp thuận exact release version và Worker allow-list cùng giá trị.
- Worker `SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON` thiếu cấu hình phải deny.
- Worker customer session/download/snapshot routes hiện là local-only candidate/default-deny.
- `1.2.3.4` trong Worker test là version tổng hợp, không chép vào Tool thực.
- Offline Lease không được dùng để lách reservation/License Server. Không tự bật offline grace.

## 6. Việc còn thiếu và ưu tiên tiếp theo

### P0 - Theo dõi AGENT-01 và hoàn thiện Windows contract consumption

AGENT-01 branch đang ở `491bee0`, PR #10. Ở trạng thái đã kiểm tra, Windows chưa tiêu thụ trực tiếp hai fixture Backend `08002f0` và `CatalogException` chưa có structured quota details. Bằng chứng đã ghi ở:

- Tool Issue #9 comment `7790456527`: follow-up yêu cầu consume fixture.
- Tool Issue #9 comment `7790553140`: ghi rõ Windows parser đang chỉ đọc `error.code` và bỏ `error.details`.

Agent tiếp nhận phải kiểm tra xem AGENT-01 đã push follow-up mới chưa trước khi giao lại. Nếu chưa, nhắc lại các yêu cầu:

1. Consume immutable `reservation_lifecycle_v1.json` và `activation_session_v1.json` từ Backend SHA `08002f0` (pinned checkout hoặc bản copy byte-exact có hash verify).
2. Test đủ 11 lifecycle vector; activation audience, required claims, TTL, public fields.
3. Mở rộng `CatalogException`/download outcome để giữ quota metadata: `retry_after`, `period_end`, `committed`, `live`, `limit`.
4. Đảm bảo `LIMIT_REACHED` không hiển thị thành invalid License Key.
5. Giữ `CatalogClientVersion=UNASSIGNED` và remote mode disabled.
6. Report exact SHA, CI, test results lên Issue #9 và Issue #10; cập nhật ledger.

### P1 - Real non-production R2 object E2E

Chưa chạy vì thiếu non-production bucket/credentials. Chỉ bắt đầu sau khi Owner cấp phép và cung cấp target non-production rõ ràng. Dùng GitHub Actions secrets/secure secret store; không ghi credentials vào code, issue, commit hoặc log. Test phải bao gồm scoped object upload/download, Range/resume nếu có, checksum/size verification, cleanup. Không tạo bucket, đổi Cloudflare plan/billing hoặc deploy nếu chưa có approval riêng.

### P2 - Cross-agent end-to-end Windows → Worker → R2

Sau khi AGENT-01 tiêu thụ shared fixtures, xây test staging liên thông: Windows adapter/client → Worker candidate → Python License Server test/local → R2 non-production. Chứng minh activation, snapshot, search/detail, reserve, GET poll same ID, download `.part`, hash/size, atomic rename, commit, cleanup/release và terminal/race behavior. Không được thay thế bằng ba CI pass độc lập.

### P3 - EPLAN GUI / MSI acceptance

Candidate MSI được AGENT-01 báo cáo nhưng chưa install/upgrade/rollback trên EPLAN thật. Cần nghiệm thu GUI/ribbon/browser/import form, MSI install/repair/uninstall/upgrade/rollback và dữ liệu EPLAN. Đây là nhiệm vụ AGENT-01/Owner, AGENT-03 phối hợp kiểm chứng API và staging; không tự cài lên máy người dùng.

### P4 - Freeze, merge và release gate

Chỉ freeze fixtures/shared contract khi AGENT-01, AGENT-02 và AGENT-03 đã tiêu thụ cùng nguồn, xử lý mismatch, có exact-head CI và Owner review. Không merge PR #12/#14/#15 hoặc PR #10/PR #11 chỉ vì CI xanh. CI xanh không đồng nghĩa production-ready.

## 7. Cách agent tiếp nhận bắt đầu công việc

### 7.1 Kiểm tra trạng thái trước thao tác

```bash
git fetch origin
git status --short
git ls-remote origin refs/heads/agent/m3-worker-snapshot-integration
git ls-remote origin refs/heads/agent/m3-worker-snapshot-v3-bootstrap
git ls-remote origin refs/heads/agent/m3-backend-reservation-contract
```

Kỳ vọng lúc bàn giao:

```text
agent/m3-worker-snapshot-integration  44d1e414c8e3b70e5a3bb2cf55808eb506b2af49
agent/m3-worker-snapshot-v3-bootstrap 940e44e428eefe681f4f3868d36bd4663119c24f
agent/m3-backend-reservation-contract  08002f01cfdfb793df394dfc8f1dccfeecdf2692
```

Nếu branch đã tiến lên, không reset về các SHA trên; đọc commit mới, PR và ledger trước. Nếu working tree không sạch, không ghi đè hoặc stash/drop tùy tiện. Không force-push.

### 7.2 Kiểm tra workflow exact-head

Trong `cloudflare/edz-edge-worker`:

```bash
npm install --no-audit --no-fund
npm run check
npm run db:migrate:local
npm run test:snapshot-lock:local
```

Đây là các bước tương ứng workflow. Phải xác nhận test dùng Backend pin đúng `08002f0` (hoặc exact SHA mới đã được review) và fixture đọc từ checkout đó. Chạy CI trên đúng HEAD cuối cùng sau mọi code change.

### 7.3 Quy trình GitHub bàn giao

Mọi thay đổi có ý nghĩa cần:

1. Branch riêng hoặc tiếp tục đúng candidate branch sau khi xác nhận không có người khác đang sửa.
2. Commit nhỏ, message nêu rõ mục đích; không amend/force-push đè lịch sử đã bàn giao.
3. Push và verify remote HEAD.
4. Mở/cập nhật PR draft vào đúng parent branch (không target `main` khi chưa có approval).
5. Ghi comment append-only vào Issue #10 với task, base SHA, previous/new SHA, paths changed, exact-head CI, tests, known gaps và rollback.
6. Append `docs/engineering-ledger/AGENT-03.md` trên branch ledger; không sửa lịch sử entries cũ.
7. Cập nhật PR #11 và đưa link comment/commit trở lại Issue #10.

## 8. Prompt bàn giao để giao trực tiếp cho agent mới

Sao chép nguyên khối nội dung sau vào agent được giao tiếp quản:

```text
Bạn là AGENT-03 successor, tiếp quản Worker / Cloudflare / D1 / R2 và cross-agent integration của dự án OUMIJIA EDZ M3.

BẮT BUỘC đọc tài liệu HANDOVER_AGENT03_2026-12-19.md trước khi sửa code.

Nguồn hiện tại:
- Worker repo: wuwenhou/oumijia-edz-python
- Worker branch: agent/m3-worker-snapshot-integration
- Expected HEAD at handoff: 44d1e414c8e3b70e5a3bb2cf55808eb506b2af49
- Snapshot parent branch: agent/m3-worker-snapshot-v3-bootstrap @ 940e44e428eefe681f4f3868d36bd4663119c24f
- Backend fixture dependency: agent/m3-backend-reservation-contract @ 08002f01cfdfb793df394dfc8f1dccfeecdf2692
- Worker PR #14 is draft/open/unmerged. Snapshot PR #12 and activation E2E PR #15 are also draft/open.
- Exact Worker CI: 49941965610 SUCCESS; 30 test files passed, 250 passed, 1 opt-in real-R2 test skipped.

Nhiệm vụ đầu tiên:
1. Đối chiếu GitHub branch HEAD, PR, CI, Issue #9/#10 và ledger hiện tại. Không tin SHA cũ nếu branch đã tiến.
2. Đọc hai Backend fixture ở đúng commit đã pin: contracts/m3/reservation_lifecycle_v1.json và contracts/m3/activation_session_v1.json.
3. Đọc Worker source/tests ở HEAD; xác nhận các behavior đã hoàn thành: quota details propagation, signed GET polling bằng cùng download_id và X-OUMIJIA-Session-Token, Backend terminal-state reconciliation trước stale D1 expiry.
4. Kiểm tra follow-up AGENT-01. Họ phải consume cùng fixtures, giữ retry_after/period_end/committed/live/limit trong Windows error model, và giữ CatalogClientVersion=UNASSIGNED. Nếu chưa làm, tiếp tục phối hợp trên Tool Issue #9; không tự sửa repo Windows nếu chưa được giao quyền.
5. Ưu tiên hoàn tất test/gap còn lại theo tài liệu, đặc biệt real non-production R2 và cross-agent staging E2E. Chỉ dùng R2 sau khi Owner phê duyệt target non-production và cấp secrets an toàn.

Quy tắc không được vi phạm:
- Không deploy Worker, không tạo/sửa production D1/R2, không đổi billing/plan, không bật customer routes.
- Không đưa License Key, session token, HMAC secret, R2 secret hoặc signed URL vào GitHub/log.
- Không merge PR hoặc freeze contract chỉ vì CI xanh.
- Không đổi owner-approved lifecycle semantics. Release sau COMMITTED = HTTP 200 COMMITTED no-op; commit sau RELEASED = 409; commit sau EXPIRED = 410; deferred polling là GET cùng download_id.
- Không force-push, không viết đè ledger, không xóa candidate/history.
- Giữ Windows CatalogClientVersion=UNASSIGNED và remote catalogue disabled cho đến Owner release approval.

Cách bàn giao kết quả:
- Làm trên branch riêng / branch candidate đúng parent, commit, push, verify exact remote HEAD.
- Mỗi batch code phải có exact-head GitHub Actions SUCCESS.
- Cập nhật Worker PR #14, Issue #10 và docs/engineering-ledger/AGENT-03.md.
- Báo cáo rõ DONE / NOT DONE / BLOCKED, SHA, CI URL, test counts, file paths, risk và rollback.
- Không hỏi lại các thông tin đã có trong tài liệu; tự kiểm tra GitHub mới nhất và tiếp tục công việc trong phạm vi quyền được cấp.
```

## 9. Rủi ro và rollback

- Worker lifecycle baseline trước đợt tích hợp Backend v1: `f079196fa88cbeb2e6f78f90bf62ca7a3aab6735`.
- Snapshot v3 parent candidate: `940e44e428eefe681f4f3868d36bd4663119c24f`.
- Backend fixture/test dependency: `08002f01cfdfb793df394dfc8f1dccfeecdf2692`.
- Windows branch: `491bee0960a1a0be7862e9a18d7d5f63828159b3`.

Nếu Worker follow-up mới lỗi, không force-reset branch. Tạo corrective commit hoặc revert commit lỗi bằng commit mới; lưu exact SHA/CI lỗi vào Issue #10 và ledger. Nếu không thể sửa an toàn, đóng PR #14 hoặc mở PR revert theo hướng dẫn Owner. Không cần production rollback vì chưa có production deployment từ candidate này.

## 10. Định nghĩa hoàn thành khi bàn giao lại

Agent successor chỉ được báo “AGENT-03 handoff complete” khi:

- Trạng thái branch/PR/CI đã được cập nhật bằng dữ liệu mới nhất.
- Windows đã consume đúng hai shared fixtures và quota details, hoặc mismatch/blocker được ghi rõ.
- Worker exact-head CI xanh sau thay đổi cuối cùng.
- Real R2 E2E được chạy thành công trong non-production sau approval, hoặc vẫn được đánh dấu SKIPPED/BLOCKED rõ ràng.
- Cross-agent staging E2E có bằng chứng liên thông; không chỉ cộng các CI riêng lẻ.
- Engineering ledger và Issue #10 có entry append-only đủ SHA/CI/rollback.
- Không có thao tác production nào ngoài phạm vi approval.

**Kết luận khi bàn giao:** Worker candidate hiện có bằng chứng local integration với Backend v1 và 250 test pass; toàn bộ M3 vẫn là candidate. Việc ưu tiên trước mắt là khép kín Windows shared-fixture/quota handling, sau đó real R2 non-production và cross-agent E2E. Chưa được phát hành hay triển khai production.