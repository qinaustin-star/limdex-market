"""Check the x86 build gates without a compiler or network access."""

import base64
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

from tools import build_curl_x86 as build


class CurlBuildTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()

    def test_pinned_inputs_match_runtime_versions(self):
        lock = json.loads(build.LOCK.read_bytes())
        inputs = lock["inputs"]
        pins = dict(line.split("==") for line in
                    (build.LOCK.parents[1] / "requirements.lock.txt").read_text().splitlines()
                    if line and not line.startswith("#"))
        self.assertEqual(set(inputs), {"curl_cffi", "libcurl", "ziglang", "cffi", "pycparser", "certifi"})
        for key, pin in inputs.items():
            self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(pin["size"], 0)
            if key in pins:
                self.assertTrue(Path(urlsplit(pin["url"]).path).name.startswith(f"{key}-{pins[key]}-")
                                or pin["url"].endswith(f"/{key}-{pins[key]}.tar.gz"))
        self.assertRegex(lock["wheel_sha256"], r"^[0-9a-f]{64}$")

    @patch.object(build, "urlopen", side_effect=AssertionError("must stay offline"))
    def test_offline_cache_is_verified_before_use(self, _):
        pin = {"url": "https://files.pythonhosted.org/a.whl", "size": 4, "sha256": sha256(b"good").hexdigest()}
        cached = self.cache / "a.whl"
        with self.assertRaises(FileNotFoundError):
            build.verified_input(pin, self.root, self.cache)
        for i, sample in enumerate((b"bad!", b"short", b"")):
            folder = self.root / str(i)
            folder.mkdir()
            cached.write_bytes(sample)
            with self.assertRaises(ValueError):
                build.verified_input(pin, folder, self.cache)
        cached.write_bytes(b"good")
        verified = build.verified_input(pin, self.root, self.cache)
        cached.write_bytes(b"edit")
        self.assertEqual(verified.read_bytes(), b"good")

    def test_wrong_machine_or_broken_signature_is_rejected(self):
        path = self.root / "_wrapper.pyd"
        for data in (b"", b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0\x64\x86"):
            path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "x86"):
                build.native_bytes(path)

    def test_wheel_hash_and_record_cover_every_entry(self):
        entries = {"binding.py": b"abc", "LICENSE": b"terms"}
        with self.assertRaisesRegex(ValueError, "Unreviewed wheel"):
            build.write_wheel(self.root, entries, "0" * 64)
        first = next(self.root.glob("*.whl")).read_bytes()
        build.write_wheel(self.cache, dict(reversed(entries.items())), sha256(first).hexdigest())
        with ZipFile(next(self.cache.glob("*.whl"))) as wheel:
            record = build.PACKAGE + ".dist-info/RECORD"
            self.assertEqual(set(wheel.namelist()), set(entries) | {record})
            rows = wheel.read(record).decode().splitlines()
            self.assertEqual(rows[-1], record + ",,")
            for name, data in entries.items():
                digest = base64.urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
                self.assertIn(f"{name},sha256={digest},{len(data)}", rows)
