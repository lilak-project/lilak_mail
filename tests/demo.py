"""The reading screen over fake mail only — for looking at it in a browser.

    python tests/demo.py [port]

Starts the fake IMAP server, a counter that records every request a mail's HTML manages
to make (it must stay at 0), and the backend on 127.0.0.1:<port> with a throwaway data
folder. Writes a sign-in token for the dev key to <tmp>/token and prints where.
"""
import datetime
import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "backend")]
TMP = Path(tempfile.mkdtemp(prefix="mail-demo-"))
os.environ["MAIL_DATA_DIR"] = str(TMP / "data")
os.environ["MAIL_DIST_DIR"] = str(HERE.parent / "dist")
for k in ("PORTAL_PORT", "PORTAL_DATA_ROOT", "PORTAL_SECRET_KEY", "ELOG_SECRET_KEY", "PORTAL_SERVICE_KEY"):
    os.environ.pop(k, None)                     # never a real portal's key or data

HITS = []


class Counter(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        HITS.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(json.dumps(HITS).encode() if self.path == "/hits" else b"x")

    def log_message(self, *a):
        pass


counter = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Counter)
threading.Thread(target=counter.serve_forever, daemon=True).start()
TRACK = f"127.0.0.1:{counter.server_address[1]}"

import test_view as tv                          # noqa: E402  (builds its own copy; only its fake mails are used here)
import uvicorn                                  # noqa: E402
from fake_imap import FakeIMAP                  # noqa: E402
from jose import jwt                            # noqa: E402
import lilak_portal_auth as auth                # noqa: E402

os.environ["MAIL_DATA_DIR"] = str(TMP / "data")
import importlib                                # noqa: E402
import main                                     # noqa: E402
main = importlib.reload(main)                   # this folder, not the test's

NOW = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
mails = tv.raw_mails()
msgs = [SimpleNamespace(uid=u, raw=raw.replace(b"evil.test", TRACK.encode()), labels=labels,
                        flags={"\\Seen"} if seen else set(), date=NOW - datetime.timedelta(days=days, minutes=u),
                        msgid=900 + u, thrid={1: 71, 3: 71}.get(u, 70 + u))
        for u, (raw, labels, days, seen) in mails.items()]
folders = {"[Gmail]/All Mail": {"flags": "\\All", "uidvalidity": 1, "msgs": msgs[:4]},
           "[Gmail]/Sent Mail": {"flags": "\\Sent", "uidvalidity": 3, "msgs": []},
           "[Gmail]/Trash": {"flags": "\\Trash", "uidvalidity": 2, "msgs": msgs[4:]}}
from fake_smtp import FakeSMTP                  # noqa: E402  (sending goes to these two, and nowhere else)
OUT = {"gmail": FakeSMTP(), "work": FakeSMTP()}
for o in OUT.values():
    threading.Thread(target=o.serve_forever, daemon=True).start()
smtp = lambda n: {"smtp_host": "127.0.0.1", "smtp_port": OUT[n].server_address[1], "smtp_mode": "plain"}   # noqa: E731
srv = FakeIMAP(folders)
threading.Thread(target=srv.serve_forever, daemon=True).start()
(TMP / "accounts.json").write_text(json.dumps([
    {"name": "gmail", "user": tv.ME, "login": srv.user, "password": srv.password, "imap_ssl": False,
     "imap_host": "127.0.0.1", "imap_port": srv.server_address[1], **smtp("gmail")},
    {"name": "work", "user": tv.WORK, "login": srv.user, "password": srv.password, "send_only": True, **smtp("work")}]))
(TMP / "token").write_text(jwt.encode({"username": "admin", "role": "manager"}, auth.SECRET_KEY, algorithm="HS256"))
port = int(sys.argv[1]) if len(sys.argv) > 1 else 8391
print(f"data {TMP}\ncounter http://{TRACK}/hits\nopen http://127.0.0.1:{port}/", flush=True)
uvicorn.run(main.app, host="127.0.0.1", port=port, log_level="warning")
