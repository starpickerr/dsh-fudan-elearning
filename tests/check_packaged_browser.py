"""Launch the offline login browser from the npm tarball, not from the build tree."""
import argparse
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        prefix = "package/server/"
        with tarfile.open(args.archive, "r:gz") as archive:
            archive.extractall(folder, members=(m for m in archive if m.name.startswith(prefix)), filter="data")
        server = Path(folder, prefix)
        binary = server / ("elearning-mcp.exe" if os.name == "nt" else "elearning-mcp")
        clean_env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "TEMP", "TMP", "HOME"}}
        help_text = subprocess.check_output([str(binary), "--help"], env=clean_env, timeout=60).decode("utf-8")
        assert "由 DSH 提供凭据" in help_text, "Packaged CLI did not return UTF-8 help in a pipe."
        cache = server / "browsers"
        if not cache.is_dir():
            raise RuntimeError("The plugin archive does not include the login browser.")
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(cache)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, chromium_sandbox=True,
                                                 proxy={"server": "http://127.0.0.1:1"})
            try:
                page = browser.new_page(offline=True)
                page.goto("data:text/html,<title>Offline login check</title>")
                assert page.title() == "Offline login check"
                print(f"Packaged Chromium {browser.version} rendered the offline page.")
            finally:
                browser.close()


if __name__ == "__main__":
    main()
