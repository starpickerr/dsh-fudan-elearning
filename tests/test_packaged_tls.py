import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from elearning_mcp import server


class PackagedTlsTest(unittest.TestCase):
    def test_only_frozen_macos_without_configured_trust_needs_the_bundled_ca(self):
        for platform, frozen, default_file, env, expected in (
            ("darwin", True, None, {}, "bundled.pem"),
            ("darwin", True, "system.pem", {}, None),
            ("darwin", True, None, {"SSL_CERT_FILE": "custom.pem"}, "custom.pem"),
            ("darwin", True, None, {"SSL_CERT_DIR": "custom"}, None),
            ("darwin", False, None, {}, None),
            ("win32", True, None, {}, None),
        ):
            with self.subTest(platform=platform, frozen=frozen, default_file=default_file, env=env):
                with (
                    patch.object(server, "cli", side_effect=lambda: self.assertEqual(os.getenv("SSL_CERT_FILE"), expected)),
                    patch.object(sys, "platform", platform),
                    patch.object(sys, "frozen", frozen, create=True),
                    patch.dict(os.environ, env, clear=True),
                    patch("ssl.get_default_verify_paths", return_value=SimpleNamespace(cafile=default_file, capath=None)),
                    patch("certifi.where", return_value="bundled.pem"),
                ):
                    runpy.run_path(str(Path(__file__).resolve().parents[1] / "mcp_server.py"), run_name="__main__")
