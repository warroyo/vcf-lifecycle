"""Files of an Avi backup: the passphrase, the paths, and the checks on a downloaded bundle."""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import string
import tarfile
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DOWNLOAD_PREFIX = "/api/configuration/export/download/"

# Object types compared with the live controller: key in the backup -> API path.
COUNTED = {
    "Tenant": "tenant",
    "Cloud": "cloud",
    "ServiceEngineGroup": "serviceenginegroup",
    "VirtualService": "virtualservice",
    "VsVip": "vsvip",
    "Pool": "pool",
    "SSLKeyAndCertificate": "sslkeyandcertificate",
}
REPORTS = ("export_file.json", "reference_checker.json")


def new_passphrase() -> str:
    """32 characters that meet Avi's rule: upper, lower, digit and one of !@#$%^&*()~."""
    chars = [secrets.choice(string.ascii_letters + string.digits) for _ in range(28)]
    for group in (string.ascii_uppercase, string.ascii_lowercase, string.digits, "~^@"):
        chars.insert(secrets.randbelow(len(chars) + 1), secrets.choice(group))
    return "".join(chars)


def paths(backup_dir: str, passphrase_dir: str, host: str, version: str) -> tuple[Path, Path]:
    """Bundle and passphrase path of a new backup. Raises ValueError if they share a folder."""
    bundles = Path(backup_dir).expanduser().resolve()
    secrets_dir = Path(passphrase_dir).expanduser().resolve()
    if bundles.is_relative_to(secrets_dir) or secrets_dir.is_relative_to(bundles):
        raise ValueError("VCF_AVI_BACKUP_DIR and VCF_AVI_PASSPHRASE_DIR must be separate folders")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    stem = f"avi-{urlsplit(host).hostname}-{version or 'unknown'}-{stamp}"
    return bundles / f"{stem}.tar.gz", secrets_dir / f"{stem}.passphrase"


def make_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def create_private(path: Path) -> int:
    """File descriptor of a new file, mode 600. Never opens one that exists."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def write_private(path: Path, text: str) -> None:
    with os.fdopen(create_private(path), "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def download_path(resp: Any) -> str | None:
    """Path of the bundle on the controller. The host in the link is never used, so the
    session goes nowhere but to the configured controller."""
    parts = urlsplit(str((resp if isinstance(resp, dict) else {}).get("download_link") or ""))
    file_id = parts.path.removeprefix(DOWNLOAD_PREFIX)
    if not parts.path.startswith(DOWNLOAD_PREFIX) or not file_id or ".." in parts.path:
        return None
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


def _passphrase_problem(data: bytes, passphrase: str) -> str | None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = [i for i in z.infolist() if i.file_size and not i.is_dir()]
        if not files:
            return "the bundle has no exported files, so the passphrase is not proven"
        if any(not i.flag_bits & 1 for i in files):
            return "the exported files are not encrypted, so the passphrase is not proven"
        try:
            # read() checks the CRC, so a wrong passphrase cannot pass.
            z.read(min(files, key=lambda i: i.file_size), pwd=passphrase.encode())
        except (RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error) as e:
            return f"the stored passphrase does not open the exported files: {e}"
    return None


def verify(
    path: Path,
    passphrase: str,
    version: str,
    before: dict[str, int],
    after: dict[str, int],
) -> tuple[dict[str, int], list[str]]:
    """Object counts in the bundle, and what is wrong with it (empty when it passed).

    Live counts are read before and after the export, because objects can change meanwhile.
    """
    problems: list[str] = []
    try:
        with tarfile.open(path) as t:
            members = {
                m.name.rsplit("/", 1)[-1]: t.extractfile(m).read()  # type: ignore[union-attr]
                for m in t
                if m.isfile()
            }
        needed = ("avi_config.json", "manifest.yml", "exported_files.zip", *REPORTS)
        missing = [n for n in needed if n not in members]
        if missing:
            return {}, [f"missing from the bundle: {', '.join(missing)}"]
        raw = members["avi_config.json"]
        if hashlib.sha1(raw).hexdigest() not in members["manifest.yml"].decode():
            problems.append("avi_config.json does not match its checksum in manifest.yml")
        config = json.loads(raw)
        tag = str(((config.get("META") or {}).get("version") or {}).get("Tag") or "unknown")
        if tag != version:
            problems.append(f"the backup is of version {tag}, the controller is {version}")
        counts = {k: len(config.get(k) or []) for k in COUNTED}
        for k, n in counts.items():
            low, high = sorted((before[k], after[k]))
            if not low <= n <= high:
                problems.append(f"{k}: {n} in the backup, {after[k]} on the controller")
        for name in REPORTS:
            summary = json.loads(members[name]).get("summary") or {}
            if summary.get("status") != "Success" or summary.get("error_count"):
                problems.append(
                    f"{name}: {summary.get('status')}, {summary.get('error_count')} errors"
                )
        problem = _passphrase_problem(members["exported_files.zip"], passphrase)
        if problem:
            problems.append(problem)
        return counts, problems
    except (OSError, EOFError, tarfile.TarError, zipfile.BadZipFile, zlib.error, ValueError,
            AttributeError, TypeError) as e:
        return {}, [*problems, f"the bundle cannot be read: {type(e).__name__}: {e}"]


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
