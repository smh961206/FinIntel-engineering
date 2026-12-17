"""使用临时进度和真实本机素材验证，不写入正式复核记录。"""

import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from finintel_poc04.desk_server import WEB, Desk, materials, server

with tempfile.TemporaryDirectory() as directory:
    folder = Path(directory)
    desk = Desk(materials(), folder)
    with server(desk, 0, WEB.parent / "artifacts/desk.js") as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            candidates = list(Path.home().glob(".cache/uv/archive-v0/*/playwright/driver/package"))
            driver = os.environ.get(
                "PLAYWRIGHT_MODULE", str(candidates[0]) if len(candidates) == 1 else "playwright"
            )
            subprocess.run(
                ["node", str(WEB / "check.cjs"), str(http.server_port), driver], check=True
            )
        finally:
            http.shutdown()
            thread.join()
    assert Desk(desk.groups, folder).rev > 0
