"""Tests for services/diagnostics_bundle.py — redaction, log selection, ZIP assembly."""
import json
import os
import time
import zipfile

import pytest

from services.diagnostics_bundle import (
    BUFFER_DUMP_PLACEHOLDER, REDACTED, allsky_buffer_dump_files, build_bundle,
    default_bundle_path, environment_info, recent_log_files, redact_config,
)


SAMPLE_CONFIG = {
    "capture_mode": "camera",
    "control_api": {"api_token": "abc123", "enabled": True},
    "weather": {"api_key": "", "location": "Perth"},
    "discord": {"webhook_url": "https://discord.com/api/webhooks/1/x", "enabled": True},
    "hermes_legacy": {"secret": "s3cr3t", "subscriptions": [{"webhook_url": "https://h/1"}]},
    "posthog_distinct_id": "uuid-1234",
    "youtube": {"client_secrets_path": "C:/x/client_secret.json"},
    "camera_profiles": {"ZWO ASI676MC": {"gain": 180, "offset": 0}},
    "zwo_selected_camera_serial": "0123456789abcdef",
    "weather_site": {"latitude": "-31.95", "longitude": "115.86", "elevation": "20"},
    "hermes": {"url": "https://private.example/hook", "event_urls": {"roof": "https://p/r"}},
}


class TestRedactConfig:
    def test_masks_secrets_at_every_level(self):
        out = redact_config(SAMPLE_CONFIG)
        assert out["control_api"]["api_token"] == REDACTED
        assert out["discord"]["webhook_url"] == REDACTED
        assert out["hermes_legacy"]["secret"] == REDACTED
        assert out["hermes_legacy"]["subscriptions"][0]["webhook_url"] == REDACTED
        assert out["posthog_distinct_id"] == REDACTED
        assert out["youtube"]["client_secrets_path"] == REDACTED

    def test_masks_location_urls_and_serial(self):
        out = redact_config(SAMPLE_CONFIG)
        assert out["zwo_selected_camera_serial"] == REDACTED
        assert out["weather_site"]["latitude"] == REDACTED
        assert out["weather_site"]["longitude"] == REDACTED
        assert out["weather_site"]["elevation"] == REDACTED
        assert out["hermes"]["url"] == REDACTED
        assert out["hermes"]["event_urls"] == REDACTED

    def test_keeps_diagnostic_values(self):
        out = redact_config(SAMPLE_CONFIG)
        assert out["camera_profiles"]["ZWO ASI676MC"] == {"gain": 180, "offset": 0}
        assert out["weather"]["location"] == REDACTED
        assert out["control_api"]["enabled"] is True

    def test_empty_secret_stays_empty(self):
        # "not configured" must remain distinguishable from "hidden"
        assert redact_config(SAMPLE_CONFIG)["weather"]["api_key"] == ""

    def test_does_not_mutate_input(self):
        original = json.dumps(SAMPLE_CONFIG, sort_keys=True)
        redact_config(SAMPLE_CONFIG)
        assert json.dumps(SAMPLE_CONFIG, sort_keys=True) == original


class TestRecentLogFiles:
    def test_filters_by_mtime_and_sorts_oldest_first(self, tmp_path):
        now = time.time()
        old = tmp_path / "sentinel.log.2026-08-01"
        mid = tmp_path / "sentinel.log.2026-09-12"
        new = tmp_path / "sentinel.log"
        for p in (old, mid, new):
            p.write_text("x")
        os.utime(old, (now - 10 * 86400, now - 10 * 86400))
        os.utime(mid, (now - 2 * 86400, now - 2 * 86400))
        os.utime(new, (now, now))
        (tmp_path / "subdir").mkdir()

        files = recent_log_files(tmp_path, days=3, now=now)
        assert [p.name for p in files] == ["sentinel.log.2026-09-12", "sentinel.log"]

    def test_missing_dir_is_empty(self, tmp_path):
        assert recent_log_files(tmp_path / "nope") == []


class TestBuildBundle:
    def test_bundle_contents(self, tmp_path):
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "sentinel.log").write_text("[2026-09-14] INFO - hello\n")
        frame = tmp_path / "raw_20260914_010203_bayer.fits"
        frame.write_bytes(b"SIMPLE")
        dest = tmp_path / "out" / "bundle.zip"

        result = build_bundle(
            dest,
            config_data=SAMPLE_CONFIG,
            log_dir=log_dir,
            summary={"app_version": "3.7.6", "notes": ["n1"]},
            extra_files={
                "frames/raw_bayer.fits": str(frame),
                "allsky/allsky_calibration.json": str(tmp_path / "missing.json"),
            },
        )

        assert result == dest and dest.is_file()
        with zipfile.ZipFile(dest) as zf:
            names = set(zf.namelist())
            assert {"logs/sentinel.log", "config.redacted.json",
                    "frames/raw_bayer.fits", "summary.json"} <= names
            assert "allsky/allsky_calibration.json" not in names

            config = json.loads(zf.read("config.redacted.json"))
            assert config["control_api"]["api_token"] == REDACTED
            assert "abc123" not in zf.read("config.redacted.json").decode()

            summary = json.loads(zf.read("summary.json"))
            assert summary["app_version"] == "3.7.6"
            assert summary["notes"] == ["n1"]
            assert "frames/raw_bayer.fits" in summary["contents"]
            assert summary["missing"] == ["allsky/allsky_calibration.json"]

    def test_default_bundle_path_and_environment(self, tmp_path):
        path = default_bundle_path(tmp_path)
        assert path.parent == tmp_path
        assert path.name.startswith("PFRSentinel_diagnostics_") and path.suffix == ".zip"
        env = environment_info("9.9.9")
        assert env["app_version"] == "9.9.9"
        assert env["python"] and env["platform"] and env["created_at"]


class TestAllskyBufferDump:
    """The newest calibration buffer dump rides along under ``allsky/``."""

    def test_newest_dump_only(self, tmp_path):
        old = tmp_path / "buffer_20260922_010000.json"
        new = tmp_path / "buffer_20260923_010000.json"
        for p in (old, new):
            p.write_text("{}")
        (tmp_path / "buffer_20260924_010000.json.tmp").write_text("half written")
        assert allsky_buffer_dump_files(tmp_path) == {
            "allsky/buffer_20260923_010000.json": str(new)}

    def test_no_dump_is_recorded_as_missing(self, tmp_path):
        assert allsky_buffer_dump_files(tmp_path / "never-created") == {
            BUFFER_DUMP_PLACEHOLDER: None}
        assert not (tmp_path / "never-created").exists()

    def test_bundle_includes_the_dump(self, tmp_path):
        dump_dir = tmp_path / "allsky"
        dump_dir.mkdir()
        dump = dump_dir / "buffer_20260923_010000.json"
        dump.write_text('{"version": 1, "frames": []}')
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        dest = tmp_path / "bundle.zip"

        build_bundle(dest, config_data=SAMPLE_CONFIG, log_dir=log_dir,
                     summary={}, extra_files=allsky_buffer_dump_files(dump_dir))
        with zipfile.ZipFile(dest) as zf:
            assert zf.read("allsky/buffer_20260923_010000.json") == dump.read_bytes()
            assert json.loads(zf.read("summary.json"))["missing"] == []

        build_bundle(dest, config_data=SAMPLE_CONFIG, log_dir=log_dir,
                     summary={}, extra_files=allsky_buffer_dump_files(tmp_path / "none"))
        with zipfile.ZipFile(dest) as zf:
            assert json.loads(zf.read("summary.json"))["missing"] == [BUFFER_DUMP_PLACEHOLDER]


class TestAlpacaRedaction:
    """Issue #43: the Alpaca camera's address and UniqueID are masked by path;
    the web server's bind host is diagnostic and stays visible."""

    CONFIG = {
        "camera_source": "alpaca",
        "alpaca_camera": {"host": "10.0.0.5", "port": 11111, "device_number": 0,
                          "unique_id": "3b2f6a1e-43a1", "name": "ZWO ASI676MC"},
        "output": {"webserver_host": "0.0.0.0", "webserver_port": 8080},
        "camera_profiles": {"alpaca:3b2f6a1e-43a1": {"gain": 120},
                            "alpaca:10.0.0.5:11111:0": {"gain": 100},
                            "ZWO ASI676MC": {"gain": 180}},
    }

    def test_host_and_unique_id_are_masked(self):
        out = redact_config(self.CONFIG)["alpaca_camera"]
        assert out["host"] == REDACTED and out["unique_id"] == REDACTED
        assert out["port"] == 11111 and out["name"] == "ZWO ASI676MC"

    def test_webserver_host_stays_visible(self):
        assert redact_config(self.CONFIG)["output"]["webserver_host"] == "0.0.0.0"

    def test_profile_keys_do_not_leak_the_identity(self):
        out = redact_config(self.CONFIG)
        text = json.dumps(out)
        assert "3b2f6a1e" not in text and "10.0.0.5" not in text
        assert sorted(v["gain"] for v in out["camera_profiles"].values()) == [100, 120, 180]
        assert out["camera_profiles"]["ZWO ASI676MC"] == {"gain": 180}

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", ""])
    def test_loopback_or_empty_host_is_kept(self, host):
        cfg = {"alpaca_camera": {"host": host, "unique_id": ""}}
        assert redact_config(cfg)["alpaca_camera"] == {"host": host, "unique_id": ""}

    def test_bundle_file_carries_the_masked_config(self, tmp_path):
        dest = build_bundle(tmp_path / "b.zip", config_data=self.CONFIG,
                            log_dir=tmp_path / "logs", summary={})
        with zipfile.ZipFile(dest) as zf:
            text = zf.read("config.redacted.json").decode()
        assert "10.0.0.5" not in text and "3b2f6a1e" not in text and "0.0.0.0" in text


class TestSizeLimit:
    """Issue #211: a bundle with a large raw frame was refused by GitHub (25 MB)."""

    def _build(self, tmp_path, extra, max_bytes):
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "sentinel.log").write_text("a line\n" * 50)
        dest = build_bundle(tmp_path / "out" / "b.zip", config_data={}, log_dir=log_dir,
                            summary={}, extra_files=extra, max_bytes=max_bytes)
        with zipfile.ZipFile(dest) as zf:
            return dest, zf.namelist(), json.loads(zf.read("summary.json"))

    def test_a_file_that_would_pass_the_limit_is_left_out_and_listed(self, tmp_path):
        big = tmp_path / "frame.fits"
        big.write_bytes(os.urandom(300_000))        # noise does not deflate
        small = tmp_path / "cal.json"
        small.write_text("{}")
        dest, names, summary = self._build(
            tmp_path, {"frames/frame.fits": str(big), "allsky/cal.json": str(small)},
            max_bytes=100_000)
        assert "frames/frame.fits" not in names
        assert "allsky/cal.json" in names and "logs/sentinel.log" in names
        assert summary["left_out_for_size"] == ["frames/frame.fits"]
        assert dest.stat().st_size < 100_000

    def test_a_large_file_that_deflates_under_the_limit_is_kept(self, tmp_path):
        dark = tmp_path / "dark.fits"
        dark.write_bytes(bytes(300_000))
        _dest, names, summary = self._build(
            tmp_path, {"frames/dark.fits": str(dark)}, max_bytes=100_000)
        assert "frames/dark.fits" in names
        assert summary["left_out_for_size"] == []

    def test_small_files_go_in_before_large_ones(self, tmp_path):
        big = tmp_path / "a_big.png"
        big.write_bytes(os.urandom(80_000))
        small = tmp_path / "z_small.json"
        small.write_bytes(os.urandom(30_000))
        _dest, names, summary = self._build(
            tmp_path, {"frames/a_big.png": str(big), "z_small.json": str(small)},
            max_bytes=100_000)
        assert "z_small.json" in names
        assert summary["left_out_for_size"] == ["frames/a_big.png"]

    def test_default_limit_is_under_githubs_25_mb(self):
        from services.diagnostics_bundle import MAX_BUNDLE_BYTES
        assert MAX_BUNDLE_BYTES < 25 * 1024 * 1024
