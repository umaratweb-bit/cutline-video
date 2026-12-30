"""Browser E2E: runs tests/js/e2e.cjs against a live inspector on a temp fixture.

Skips cleanly when Node, Chromium, or puppeteer-core is unavailable.
"""

import os
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

from helpers import TempProjectCase, build_basic_project

from cutline import operations
from cutline.server import create_server

ROOT = Path(__file__).resolve().parents[1]
PUPPETEER_CANDIDATES = [
    ROOT / "node_modules" / "puppeteer-core",
    ROOT / "node_modules" / "hyperframes" / "node_modules" / "puppeteer-core",
    Path(__file__).resolve().parents[3] / "pipeline" / "engines" / "experiments" / "hyperframes" / "node_modules" / "puppeteer-core",
]
PUPPETEER = next((p for p in PUPPETEER_CANDIDATES if p.exists()), None)
CHROMIUM = Path(os.environ.get("CHROME_PATH") or "/usr/bin/chromium")
NODE = shutil.which("node")
E2E_SCRIPT = Path(__file__).resolve().parent / "js" / "e2e.cjs"


@unittest.skipUnless(NODE and CHROMIUM.is_file() and PUPPETEER is not None, "node, chromium, or puppeteer-core unavailable")
class BrowserE2ETests(TempProjectCase):
    def setUp(self):
        super().setUp()
        self.project = build_basic_project(self.tmp / "browser-piece")
        operations.cmd_overlay_add(
            self.project, text="KEY POINT", style="callout", slot="top-right",
            from_word="Cutline", hold_ms=2000,
        )
        self.server = create_server(self.project, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_inspector_end_to_end_in_chromium(self):
        env = os.environ.copy()
        env["CUTLINE_URL"] = f"http://127.0.0.1:{self.port}"
        env["CUTLINE_PUPPETEER"] = str(PUPPETEER)
        env["CUTLINE_CHROMIUM"] = str(CHROMIUM)
        proc = subprocess.run(
            [NODE, str(E2E_SCRIPT)],
            cwd=str(E2E_SCRIPT.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            self.fail(
                f"browser e2e exited {proc.returncode}\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
            )
        self.assertIn("E2E PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
