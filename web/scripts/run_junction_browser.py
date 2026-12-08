#!/usr/bin/env python3
"""Run junction browser checks with disposable data, never the user's database.

Use the console's Python environment and set PLAYWRIGHT_NODE_MODULES to a
node_modules directory containing Playwright. Chromium must be installed.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    web = Path(__file__).resolve().parents[1]
    artifacts = (args.artifacts or Path(tempfile.mkdtemp(prefix="athena-junction-captures-"))).resolve()
    artifacts.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="athena-junction-browser-") as scratch:
        scratch = Path(scratch)
        env = os.environ.copy()
        for name in ("ATHENA_DB_PATH", "ATHENA_MEDIA_ROOT", "ATHENA_SECURE_SSL", "DJANGO_SECRET_KEY"):
            env.pop(name, None)
        env.update(
            DJANGO_DEBUG="1", ATHENA_DATA_HOME=str(scratch / "data"),
            ATHENA_ALLOWED_HOSTS="127.0.0.1,localhost,testserver",
            ATHENA_S3_BUCKET="", ATHENA_S3_ACCESS_KEY_ID="", ATHENA_S3_SECRET_ACCESS_KEY="",
        )
        Path(env["ATHENA_DATA_HOME"]).mkdir()
        session_file = scratch / "session"
        env["ATHENA_JUNCTION_SESSION_FILE"] = str(session_file)
        seed = """
import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'athena_web.settings')
django.setup()
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from pathlib import Path
call_command('migrate', verbosity=0)
user = get_user_model().objects.create_user('junction-browser-viewer')
group, _ = Group.objects.get_or_create(name='Athena Viewer')
user.groups.add(group)
client = Client()
client.force_login(user)
path = Path(os.environ['ATHENA_JUNCTION_SESSION_FILE'])
path.write_text(client.cookies['sessionid'].value)
path.chmod(0o600)
"""
        subprocess.run([sys.executable, "-c", seed], cwd=web, env=env, check=True)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (scratch / "server.log").open("w+") as log:
            server = subprocess.Popen(
                [sys.executable, "manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"],
                cwd=web, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                ready = False
                for _ in range(100):
                    if server.poll() is not None:
                        break
                    try:
                        with urllib.request.urlopen(base + "/healthz", timeout=1) as response:
                            ready = response.status == 200
                    except (urllib.error.URLError, TimeoutError):
                        pass
                    if ready:
                        break
                    time.sleep(0.2)
                if not ready:
                    raise RuntimeError("The disposable junction server did not start.")
                result = subprocess.run(
                    ["node", str(web / "scripts/junction_browser.mjs"),
                     "--base", base, "--session-file", str(session_file), "--artifacts", str(artifacts)],
                    cwd=web, env=env,
                )
                if result.returncode:
                    log.seek(0)
                    print(log.read()[-4000:], file=sys.stderr)
                return result.returncode
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    raise SystemExit(main())
