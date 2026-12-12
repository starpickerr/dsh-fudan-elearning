"""Check the frozen CLI, Windows file dependency, and bundled Chromium."""
import argparse
import os
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    server = parser.parse_args().server
    binary = server / ("elearning-mcp.exe" if os.name == "nt" else "elearning-mcp")
    if os.name == "nt":
        from PyInstaller.archive.readers import CArchiveReader

        assert (server / "_internal").is_dir(), "Windows must reuse the cached runtime rather than extracting it on every launch."
        modules = CArchiveReader(str(binary)).open_embedded_archive("PYZ.pyz").toc
        assert "win32timezone" in modules, "Frozen Windows downloads cannot read file metadata without win32timezone."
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
