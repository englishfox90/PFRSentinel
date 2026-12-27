"""Diagnostics bundle — one ZIP a user can attach to a bug report.

Pure file assembly: logs from the last few days, a redacted config, the
all-sky calibration files, whatever frame files the caller hands over, and a
``summary.json`` describing the environment and what was (and was not)
included. Nothing here touches Qt or the camera; the controller decides what
goes in.
"""
import copy
import json
import os
import platform
import sys
import time
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from .logger import app_logger

# Any config key containing one of these is masked. Matched case-insensitively
# on the key name at every nesting level, so a new secret under a new section
# is caught without an allow-list update. Location, private endpoint URLs and
# the camera serial are masked too: the bundle is meant for a public issue.
SENSITIVE_KEY_MARKERS = (
    'token', 'secret', 'webhook', 'api_key', 'apikey', 'password',
    'distinct_id', 'client_secrets',
    'latitude', 'longitude', 'location', 'elevation', 'url', 'serial',
)
REDACTED = '<redacted>'

BUNDLE_PREFIX = 'PFRSentinel_diagnostics'
DEFAULT_LOG_DAYS = 3
# Recorded under ``missing`` when a rig has never written a buffer dump, so
# the summary says so the same way it does for an absent calibration file.
BUFFER_DUMP_PLACEHOLDER = 'allsky/buffer_*.json'
# GitHub refuses a ZIP attachment over 25 MB (issue #211: a bundle with a raw
# frame from a large sensor could not be attached). The margin covers the
# summary and the ZIP's own directory.
MAX_BUNDLE_BYTES = 24 * 1024 * 1024


def redact_config(data):
    """Deep copy of ``data`` with sensitive values masked.

    Empty values stay empty so the reader can tell "not configured" from
    "configured but hidden" — that distinction is often the whole diagnosis.
    """
    return _redact_alpaca(_redact(copy.deepcopy(data)))


_LOOPBACK_HOSTS = ('', 'localhost', '127.0.0.1', '::1')
ALPACA_PROFILE_PREFIX = 'alpaca:'


def _redact_alpaca(data):
    """Mask the Alpaca camera's address and UniqueID by path.

    A generic ``host`` marker would also hide ``webserver_host`` (0.0.0.0 vs
    127.0.0.1 is useful support information), so these are matched by where
    they sit. A loopback host stays visible: it reveals nothing and is the
    usual cause of pointing the camera at PFR's own SafetyMonitor port. The
    profile keys under ``camera_profiles`` carry the same identity.
    """
    if not isinstance(data, dict):
        return data
    alpaca = data.get('alpaca_camera')
    if isinstance(alpaca, dict):
        host = str(alpaca.get('host') or '').strip()
        if host.lower() not in _LOOPBACK_HOSTS:
            alpaca['host'] = REDACTED
        if alpaca.get('unique_id') not in ('', None):
            alpaca['unique_id'] = REDACTED
    profiles = data.get('camera_profiles')
    if isinstance(profiles, dict):
        masked = {}
        for n, (key, value) in enumerate(profiles.items(), 1):
            if str(key).startswith(ALPACA_PROFILE_PREFIX):
                key = f"{ALPACA_PROFILE_PREFIX}{REDACTED}-{n}"
            masked[key] = value
        data['camera_profiles'] = masked
    return data


def _redact(node):
    if isinstance(node, dict):
        for key, value in list(node.items()):
            if _is_sensitive(key):
                if value not in ('', None, [], {}):
                    node[key] = REDACTED
            else:
                node[key] = _redact(value)
        return node
    if isinstance(node, list):
        return [_redact(item) for item in node]
    return node


def _is_sensitive(key) -> bool:
    name = str(key).lower()
    return any(marker in name for marker in SENSITIVE_KEY_MARKERS)


def recent_log_files(log_dir, days=DEFAULT_LOG_DAYS, now=None):
    """Log files under ``log_dir`` modified within the last ``days`` days.

    Rotated files carry a date suffix (``sentinel.log.2026-09-04``), so the
    match is on the modification time rather than the name.
    """
    log_dir = Path(log_dir)
    if not log_dir.is_dir():
        return []
    cutoff = (now if now is not None else time.time()) - days * 86400
    files = [
        p for p in log_dir.iterdir()
        if p.is_file() and p.stat().st_mtime >= cutoff
    ]
    return sorted(files, key=lambda p: p.stat().st_mtime)


def environment_info(version) -> dict:
    return {
        'app_version': version,
        'python': sys.version.split()[0],
        'platform': platform.platform(),
        'machine': platform.machine(),
        'frozen': bool(getattr(sys, 'frozen', False)),
        'created_at': datetime.now().astimezone().isoformat(timespec='seconds'),
    }


def allsky_buffer_dump_files(dump_dir) -> dict:
    """``{arcname: path}`` for the newest calibration buffer dump.

    Same shape as the calibration entries the controller builds, so it drops
    straight into ``extra_files``. Only the newest dump goes in: the older
    ones are the same rig on earlier escapes, and the bundle is attached to
    a GitHub issue with a size limit.
    """
    # Function-level: this module stays a light, pure file assembler; the
    # dump's naming lives with the dump, behind the whole allsky package.
    from .allsky.buffer_dump import newest_dump
    newest = newest_dump(dump_dir)
    if newest is None:
        return {BUFFER_DUMP_PLACEHOLDER: None}
    return {f'allsky/{newest.name}': str(newest)}


def allsky_calibration_history_files() -> dict:
    """``{arcname: path}`` for every calibration history entry
    (allsky/calibration_history.py): which model was live when, and what
    replaced it — the question a "my calibration is gone" report asks.
    Retention bounds the count to a few dozen ~2 KB files."""
    from .allsky.calibration_history import bundle_files
    try:
        return bundle_files()
    except Exception:
        return {}


def default_bundle_path(base_dir) -> Path:
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return Path(base_dir) / f'{BUNDLE_PREFIX}_{stamp}.zip'


def _deflated_size(path) -> int:
    """Bytes ``path`` takes once deflated, read in chunks (never held whole)."""
    packer = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    size = 0
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            size += len(packer.compress(chunk))
    return size + len(packer.flush())


def _fits(path, used: int, max_bytes: int) -> bool:
    """Would ``path`` still leave the ZIP under ``max_bytes``? Measures the
    deflated size only when the file's size on disk does not settle it."""
    room = max_bytes - used
    if os.path.getsize(path) <= room:
        return True
    return _deflated_size(path) <= room


def build_bundle(dest_zip, *, config_data, log_dir, summary,
                 extra_files=None, log_days=DEFAULT_LOG_DAYS,
                 max_bytes=MAX_BUNDLE_BYTES) -> Path:
    """Write the bundle and return its path.

    Args:
        dest_zip: Output ``.zip`` path (parent directory is created).
        config_data: The live config dict; redacted before writing.
        log_dir: Directory holding ``sentinel.log`` and its rotations.
        summary: Dict written as ``summary.json``; the list of files actually
            included is appended under ``"contents"``.
        extra_files: ``{arcname: path}`` of additional files (frames,
            calibration JSON). Missing paths are skipped and recorded in the
            summary rather than failing the whole export.
        log_days: How many days of logs to include.
        max_bytes: Size the ZIP must stay under. Logs and the config always go
            in; extra files are added smallest first, and one that would take
            the ZIP past the limit is left out and listed in the summary under
            ``"left_out_for_size"``.
    """
    dest_zip = Path(dest_zip)
    dest_zip.parent.mkdir(parents=True, exist_ok=True)

    contents = []
    missing = []
    left_out = []
    with zipfile.ZipFile(dest_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
        for log_file in recent_log_files(log_dir, log_days):
            arcname = f'logs/{log_file.name}'
            zf.write(log_file, arcname)
            contents.append(arcname)

        zf.writestr('config.redacted.json',
                    json.dumps(redact_config(config_data), indent=2, default=str))
        contents.append('config.redacted.json')

        present = []
        for arcname, path in (extra_files or {}).items():
            if path and os.path.isfile(path):
                present.append((os.path.getsize(path), arcname, path))
            else:
                missing.append(arcname)
        for _size, arcname, path in sorted(present):
            if _fits(path, zf.fp.tell(), max_bytes):
                zf.write(path, arcname)
                contents.append(arcname)
            else:
                left_out.append(arcname)

        summary = dict(summary)
        summary['contents'] = contents
        summary['missing'] = missing
        summary['left_out_for_size'] = left_out
        summary['size_limit_mb'] = round(max_bytes / (1024 * 1024), 1)
        zf.writestr('summary.json', json.dumps(summary, indent=2, default=str))

    app_logger.info(
        f"Diagnostics bundle written: {dest_zip} "
        f"({len(contents) + 1} files, {dest_zip.stat().st_size // 1024} KB)"
    )
    if left_out:
        app_logger.warning(
            f"Diagnostics bundle: left out {', '.join(left_out)} to stay under "
            f"{max_bytes // (1024 * 1024)} MB, the most a GitHub issue accepts"
        )
    return dest_zip
