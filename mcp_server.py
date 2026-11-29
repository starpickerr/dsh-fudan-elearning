"""Run the independent elearning MCP server over standard stdio."""

import os
import ssl
import sys

import certifi

from elearning_mcp.server import cli

if __name__ == "__main__":
    if (
        getattr(sys, "frozen", False)
        and sys.platform == "darwin"
        and "SSL_CERT_FILE" not in os.environ
        and "SSL_CERT_DIR" not in os.environ
    ):
        # Frozen OpenSSL can point at the build machine's Python certificate paths.
        trust = ssl.get_default_verify_paths()
        if not (trust.cafile or trust.capath):
            os.environ["SSL_CERT_FILE"] = certifi.where()
    cli()
