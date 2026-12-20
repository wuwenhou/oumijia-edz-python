"""Shared constants: public sheet headers, statuses and source channels.

The header lists are the contract with ``SQ_Lite_EDZ_2026-12-19.xlsx``.
Order matters: the exporter writes the same sheet names and column order.
"""
from __future__ import annotations

SCHEMA_VERSION = 3

SHEET_DOWNLOADS = "Downloads"
SHEET_UPLOADS = "Uploads"
SHEET_ERRORS = "Errors"

DOWNLOAD_HEADERS = [
    "STT",
    "Nhóm nguồn",
    "Link nguồn",
    "Loại",
    "Tên tệp",
    "Tên bộ (7z nhiều phần)",
    "Phần",
    "Dung lượng (bytes)",
    "Dung lượng (GB)",
    "Ngày gửi (UTC)",
    "Ngày gửi (VN, UTC+7)",
    "Message ID",
    "Chat ID",
    "Ghi chú",
]

UPLOAD_HEADERS = [
    "STT",
    "Tên tệp",
    "Loại",
    "Dung lượng (bytes)",
    "Dung lượng (GB)",
    "Ngày gửi (UTC)",
    "Ngày gửi (VN, UTC+7)",
    "Message ID",
    "Chat ID",
    "Trạng thái DB cũ",
    "Ghi chú",
]

ERROR_HEADERS = [
    "STT",
    "Nhóm lỗi",
    "Tên tệp / Part",
    "File nguồn",
    "Message ID",
    "Nguyên nhân",
    "Trạng thái",
    "Thời điểm (UTC)",
    "Ghi chú",
]

# Physical SQLite columns, in export order.
DOWNLOAD_COLUMNS = [
    "stt",
    "source_group",
    "source_link",
    "kind",
    "file_name",
    "set_name",
    "part",
    "size_bytes",
    "size_gb",
    "sent_utc",
    "sent_vn",
    "message_id",
    "chat_id",
    "note",
]

UPLOAD_COLUMNS = [
    "stt",
    "file_name",
    "kind",
    "size_bytes",
    "size_gb",
    "sent_utc",
    "sent_vn",
    "message_id",
    "chat_id",
    "legacy_status",
    "note",
]

ERROR_COLUMNS = [
    "stt",
    "error_group",
    "file_part",
    "source_file",
    "message_id",
    "reason",
    "status",
    "occurred_utc",
    "note",
]

# Download kinds (column "Loại").
KIND_7Z_SINGLE = "7z đơn"
KIND_7Z_MULTI = "7z nhiều phần"
KIND_EDZ = "EDZ"
KIND_OTHER = "Khác"
KNOWN_KINDS = frozenset({KIND_7Z_SINGLE, KIND_7Z_MULTI, KIND_EDZ, KIND_OTHER})
SUPPORTED_KINDS = frozenset({KIND_7Z_SINGLE, KIND_7Z_MULTI, KIND_EDZ})

# Owner decision: these three oversized sets are skipped (internal marker only).
OVERSIZED_SETS = frozenset(
    {
        "LS Electric.7z",
        "Schneider Electric.7z",
        "Mitsubishi.7z",
    }
)

# Destination channel: "Eplan EDZ Data Portal".
DEST_CHAT_ID = -1004349174061

# Operator control group ("OUMIJIA EDZ Control") used for alerts and commands.
CONTROL_CHAT_ID = -1004306762566

# Source channels confirmed in the control workbook.
SOURCE_CHANNELS = [
    {
        "chat_id": -1001188194766,
        "source_group": "Eplan Database 💾",
        "source_link": "https://t.me/eplan_base_edz",
    },
    {
        "chat_id": -1004306762566,
        "source_group": "OUMIJIA EDZ Control",
        "source_link": "https://t.me/+VvKRFDg1z3A5YmY1",
    },
    {
        "chat_id": -1002332717534,
        "source_group": "EPLAN4U Community chat",
        "source_link": "https://t.me/EPLAN4UCHAT",
    },
]

# Severe error groups written to the Errors sheet.
ERR_GROUP_CORRUPT = "File hỏng / không đọc được"
ERR_GROUP_MISSING_VOLUME = "Thiếu phần trong bộ 7z"
ERR_GROUP_NO_EDZ = "7z không chứa EDZ"
ERR_GROUP_SPLIT_VERIFY = "edzsplit/verify thất bại"
ERR_GROUP_INVALID_OUTPUT = "Output không hợp lệ"
ERR_GROUP_UNSUPPORTED = "Loại không hỗ trợ"
ERR_GROUP_TELEGRAM_REJECTED = "Telegram từ chối vĩnh viễn"

ERROR_GROUPS = (
    ERR_GROUP_CORRUPT,
    ERR_GROUP_MISSING_VOLUME,
    ERR_GROUP_NO_EDZ,
    ERR_GROUP_SPLIT_VERIFY,
    ERR_GROUP_INVALID_OUTPUT,
    ERR_GROUP_UNSUPPORTED,
    ERR_GROUP_TELEGRAM_REJECTED,
)

# Errors sheet status lifecycle.
ERR_STATUS_PART_DELETED = "Đã xóa EDZ lỗi"
ERR_STATUS_WAIT_SOURCE = "Chờ xóa file nguồn"
ERR_STATUS_SOURCE_DELETED = "Đã xóa file nguồn"
ERR_STATUS_PART_AND_SOURCE_DELETED = "Đã xóa EDZ lỗi; đã xóa file nguồn"

# Status written to Uploads for rows confirmed posted by this pipeline.
UPLOAD_STATUS_ACK = "ACK – đã đăng"

# Internal unit statuses.
UNIT_PENDING = "pending"
UNIT_IN_PROGRESS = "in_progress"
UNIT_RETRY_WAIT = "retry_wait"
UNIT_PAUSED = "paused"
UNIT_DONE = "done"
UNIT_SKIPPED = "skipped"

# Terminal unit statuses (never picked again by the runner).
UNIT_TERMINAL = frozenset({UNIT_DONE, UNIT_SKIPPED})

SKIP_UNSUPPORTED = "unsupported_kind"
SKIP_OVERSIZED = "oversized_set"

# Internal origin item statuses (one origin = one EDZ file inside a source).
ORIGIN_PENDING = "pending"
ORIGIN_EXPANDED = "expanded"
ORIGIN_SPLIT_DONE = "split_done"
ORIGIN_DONE = "done"
ORIGIN_FAILED = "failed"

# Internal output part statuses.
PART_READY = "ready"
PART_POSTING = "posting"
PART_POSTED = "posted"
PART_DUPLICATE = "duplicate"
PART_ERROR_DELETED = "error_deleted"
PART_FINAL_STATUSES = frozenset({PART_POSTED, PART_DUPLICATE, PART_ERROR_DELETED})
