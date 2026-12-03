"""Build this independent Server; no Stella business is bundled by Core."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--build-dir", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    build = args.build_dir.resolve() if args.build_dir else root / "build"
    build_env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(build / "cache")}
    windows_imports = []
    if os.name == "nt":
        # GetFileInformationByHandle loads this dynamically to convert Windows timestamps.
        windows_imports = ["--hidden-import", "win32timezone"]
        # A venv based on Conda borrows extension DLLs from the base interpreter.
        dll_dir = Path(sys.base_prefix) / "Library" / "bin"
        if dll_dir.is_dir():
            build_env["PATH"] = os.pathsep.join((str(dll_dir), build_env.get("PATH", "")))
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            # MCP and redirected CLI output are UTF-8 even on legacy Windows code pages.
            "--python-option",
            "X utf8",
            "--onefile" if os.name == "nt" else "--onedir",
            "--name",
            "elearning-mcp",
            "--distpath",
            str(args.dist_dir.resolve()),
            "--workpath",
            str(build / "work"),
            "--specpath",
            str(build),
            "--paths",
            str(root),
            "--collect-submodules",
            "mcp.server.lowlevel",
            "--collect-submodules",
            "mcp.shared",
            "--collect-data",
            "elearning_mcp",
            *windows_imports,
            "--exclude-module",
            "pytest",
            "--exclude-module",
            "numpy",
            "--exclude-module",
            "torch",
            str(root / "mcp_server.py"),
        ],
        check=True,
        cwd=root,
        env=build_env,
    )
