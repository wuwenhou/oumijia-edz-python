"""Subprocess wrappers for 7z and edzsplit with archive safety guards.

Only two external tools are used in the clean-room pipeline:
  * p7zip ``7z`` for listing, integrity tests and guarded single-member
    extraction to stdout (never extracting an untrusted tree);
  * ``edzsplit`` for EDZ inspection, splitting and structural verification.

All member paths are validated before use: no absolute paths, drive letters,
``..`` segments, control characters or links.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .names import safe_basename, safe_member

_BLANK_LINE_RE = re.compile(r"\r?\n\s*\r?\n")
_LINK_RE = re.compile(r"(^|\s)l[rwx-]{6,}")


class ToolError(Exception):
    """Base error for external tool invocations."""


class CorruptArchiveError(ToolError):
    """Archive cannot be listed, tested or extracted."""


class UnsafeArchiveError(ToolError):
    """Archive contains traversal paths, links or exceeds configured limits."""


class SplitError(ToolError):
    """edzsplit split failed or reported warnings (non-zero exit code)."""


class VerifyError(ToolError):
    """edzsplit verify / inspect failed."""


@dataclass(frozen=True)
class ArchiveMember:
    path: str
    size: int


@dataclass
class ArchiveListing:
    members: list[ArchiveMember] = field(default_factory=list)
    nested_edz: list[ArchiveMember] = field(default_factory=list)
    total_size: int = 0
    # ``Solid = +`` in the 7z header: extracting separate members re-decodes
    # the solid block from its start each time (see D22 / extract_members).
    solid: bool = False


@dataclass
class EdzInspection:
    part_packages: int
    nested_edz_entries: int = 0
    entries: int = 0
    packages: int = 0
    has_manifest: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ArchiveLimits:
    max_files: int = 200_000
    max_unpack_bytes: int = 500 * 1024 * 1024 * 1024  # 500 GiB safety cap


@dataclass
class ToolTimeouts:
    list: int = 1800
    test: int = 12 * 3600
    extract: int = 3600
    extract_batch: int = 12 * 3600
    inspect: int = 600
    verify: int = 3600
    split: int = 12 * 3600


def tail(text: str, limit: int = 900) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[-limit:]


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_listing_slt(output: str, limits: ArchiveLimits | None = None) -> ArchiveListing:
    """Parse ``7z l -slt -sccUTF-8`` output into a guarded listing."""
    limits = limits or ArchiveLimits()
    members: list[ArchiveMember] = []
    total = 0
    solid = False
    for block in _BLANK_LINE_RE.split(output.replace("\r\n", "\n")):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if " = " in line:
                key, value = line.split(" = ", 1)
                fields[key.strip()] = value.strip()
        if fields.get("Solid") == "+":
            solid = True
        raw_path = fields.get("Path")
        attrs = fields.get("Attributes", "")
        is_dir = (
            fields.get("Folder") == "+"
            or attrs.startswith("D")
            or attrs.startswith("d")
        )
        if not raw_path or "Size" not in fields or is_dir:
            continue
        if not safe_member(raw_path):
            raise UnsafeArchiveError(f"Unsafe archive member path: {raw_path!r}")
        if "Symbolic Link" in block or "Hard Link" in block or _LINK_RE.search(fields.get("Attributes", "")):
            raise UnsafeArchiveError(f"Link entry disallowed: {raw_path!r}")
        try:
            size = int(fields["Size"])
        except ValueError as exc:
            raise CorruptArchiveError(f"Invalid member size for {raw_path!r}") from exc
        if size < 0:
            raise CorruptArchiveError(f"Negative member size for {raw_path!r}")
        members.append(ArchiveMember(raw_path, size))
        total += size
        if len(members) > limits.max_files:
            raise UnsafeArchiveError("Archive exceeds max_files limit")
        if total > limits.max_unpack_bytes:
            raise UnsafeArchiveError("Archive exceeds max_unpack_bytes limit")
    nested = [m for m in members if m.path.replace("\\", "/").lower().endswith(".edz")]
    return ArchiveListing(members=members, nested_edz=nested, total_size=total, solid=solid)


class RealToolbox:
    """Real 7z + edzsplit implementation of the processing toolbox."""

    def __init__(
        self,
        sevenzip: str | None = None,
        edzsplit: str | None = None,
        *,
        limits: ArchiveLimits | None = None,
        timeouts: ToolTimeouts | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.sevenzip = sevenzip or os.environ.get("EDZ_LITE_7Z") or shutil.which("7z") or "7z"
        self.edzsplit = edzsplit or os.environ.get("EDZ_LITE_EDZSPLIT") or shutil.which("edzsplit") or "edzsplit"
        self.limits = limits or ArchiveLimits()
        self.timeouts = timeouts or ToolTimeouts()
        self.env = env

    # -- helpers ---------------------------------------------------------
    def _run(self, args: list[str], timeout: int) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                env=self.env,
            )
        except FileNotFoundError as exc:
            raise ToolError(f"Tool not found: {args[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ToolError(f"Tool timed out after {timeout}s: {args[0]}") from exc

    @staticmethod
    def _text(data: bytes | None) -> str:
        return (data or b"").decode("utf-8", errors="replace")

    # -- 7z --------------------------------------------------------------
    def list_archive(self, archive: Path) -> ArchiveListing:
        proc = self._run(
            [self.sevenzip, "l", "-slt", "-sccUTF-8", str(archive)],
            self.timeouts.list,
        )
        if proc.returncode != 0:
            raise CorruptArchiveError(
                f"7z list failed (rc={proc.returncode}): {tail(self._text(proc.stderr) or self._text(proc.stdout))}"
            )
        listing = parse_listing_slt(self._text(proc.stdout), self.limits)
        if not listing.members:
            raise CorruptArchiveError("Archive contains no listed files")
        return listing

    def test_archive(self, archive: Path) -> tuple[bool, str]:
        proc = self._run(
            [self.sevenzip, "t", "-sccUTF-8", str(archive)],
            self.timeouts.test,
        )
        detail = tail(self._text(proc.stderr) or self._text(proc.stdout))
        return proc.returncode == 0, detail

    def extract_member(self, archive: Path, member_path: str, destination: Path) -> None:
        if not safe_member(member_path):
            raise UnsafeArchiveError(f"Unsafe extraction request: {member_path!r}")
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".partial")
        args = [self.sevenzip, "x", "-so", "-spd", "-sccUTF-8", str(archive), member_path]
        try:
            process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=self.env,
            )
        except FileNotFoundError as exc:
            raise ToolError(f"Tool not found: {self.sevenzip}") from exc
        total = 0
        try:
            assert process.stdout is not None
            with partial.open("wb") as out:
                while True:
                    chunk = process.stdout.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.limits.max_unpack_bytes:
                        process.kill()
                        raise UnsafeArchiveError("Extracted member exceeded size cap")
                    out.write(chunk)
            try:
                rc = process.wait(timeout=self.timeouts.extract)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.wait()
                raise ToolError("7z extraction timed out") from exc
            if rc != 0:
                raise CorruptArchiveError(f"7z extract failed (rc={rc}) for {member_path!r}")
            partial.replace(destination)
        except BaseException:
            if process.poll() is None:
                process.kill()
                process.wait()
            partial.unlink(missing_ok=True)
            raise

    def extract_members(self, archive: Path, members: list[str], out_dir: Path) -> None:
        """Extract an exact batch of validated members into a fresh directory.

        One ``7z x`` pass decodes a solid archive block only once for the whole
        batch instead of once per member (D22).  Every member path is validated
        again here; callers must pass a private directory they own and remove
        it afterwards.
        """
        if not members:
            return
        for member_path in members:
            if not safe_member(member_path):
                raise UnsafeArchiveError(f"Unsafe extraction request: {member_path!r}")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        args = [
            self.sevenzip, "x", "-y", "-spd", "-sccUTF-8", f"-o{out_dir}",
            str(archive), "--", *members,
        ]
        proc = self._run(args, self.timeouts.extract_batch)
        if proc.returncode != 0:
            detail = tail(self._text(proc.stderr) or self._text(proc.stdout))
            raise CorruptArchiveError(
                f"7z batch extract failed (rc={proc.returncode}): {detail}"
            )

    # -- edzsplit --------------------------------------------------------
    def inspect_edz(self, archive: Path) -> EdzInspection:
        proc = self._run(
            [self.edzsplit, "inspect", str(archive), "--json"],
            self.timeouts.inspect,
        )
        out = self._text(proc.stdout)
        if proc.returncode != 0:
            raise VerifyError(
                f"edzsplit inspect failed (rc={proc.returncode}): {tail(self._text(proc.stderr) or out)}"
            )
        start = out.find("{")
        if start < 0:
            raise VerifyError("edzsplit inspect returned no JSON")
        try:
            data = json.loads(out[start:])
        except json.JSONDecodeError as exc:
            raise VerifyError(f"edzsplit inspect JSON invalid: {exc}") from exc
        part_packages = data.get("partPackages")
        if part_packages is None:
            part_packages = (data.get("packageTypes") or {}).get("part")
        if part_packages is None:
            part_packages = data.get("packages")
        if not isinstance(part_packages, int):
            raise VerifyError("edzsplit inspect JSON has no part package count")
        return EdzInspection(
            part_packages=part_packages,
            nested_edz_entries=int(data.get("nestedEdzEntries") or 0),
            entries=int(data.get("entries") or 0),
            packages=int(data.get("packages") or 0),
            has_manifest=bool(data.get("hasManifest", False)),
            raw=data,
        )

    def verify_edz(self, archive: Path) -> tuple[bool, str]:
        proc = self._run(
            [self.edzsplit, "verify", str(archive)],
            self.timeouts.verify,
        )
        detail = tail(self._text(proc.stdout) + "\n" + self._text(proc.stderr))
        return proc.returncode == 0, detail

    def split_edz(self, archive: Path, out_dir: Path, log_path: Path | None = None) -> tuple[int, str]:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        args = [
            self.edzsplit, "split", str(archive),
            "--out", str(out_dir),
            "--closure", "full",
            "--strict-part",
            # One part writer at a time bounds peak memory and temporary disk
            # use (same setting as production v23's split_one).
            "--jobs", "1",
        ]
        if log_path is not None:
            args += ["--log", str(log_path)]
        proc = self._run(args, self.timeouts.split)
        combined = tail(self._text(proc.stdout) + "\n" + self._text(proc.stderr), 1800)
        return proc.returncode, combined

    def tool_versions(self) -> dict[str, Any]:
        """Read-only diagnostic for ``check-tools``."""
        info: dict[str, Any] = {"sevenzip": self.sevenzip, "edzsplit": self.edzsplit}
        for name, args in (
            ("sevenzip_version", [self.sevenzip]),
            ("edzsplit_help", [self.edzsplit, "help"]),
        ):
            try:
                proc = self._run(args, 20)
                info[name + "_ok"] = True
                info[name + "_rc"] = proc.returncode
                info[name + "_head"] = tail(self._text(proc.stdout) or self._text(proc.stderr), 200)
            except ToolError as exc:
                info[name + "_ok"] = False
                info[name + "_error"] = str(exc)
        return info


def extract_safe_basename(member_path: str) -> str:
    """Return the safe base filename for an archive member path."""
    return safe_basename(member_path)
