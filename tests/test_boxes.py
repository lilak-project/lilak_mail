"""Further mailboxes (one per project): who enters, and that none of them sees another's.
Fake data only, no mail server. Run: python tests/test_boxes.py (or pytest)."""
import atexit
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "backend")]
TMP = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, TMP, True)
for k in ("PORTAL_PORT", "PORTAL_DATA_ROOT", "PORTAL_SERVICE", "MAIL_FIRST", "MAIL_UNLOCK_MARK", "MAIL_ACCOUNTS", "MAIL_OWNER"):
    os.environ.pop(k, None)
os.environ["MAIL_DATA_DIR"] = str(TMP / "data")

import lilak_portal_auth as auth               # noqa: E402
from fastapi.testclient import TestClient      # noqa: E402
from jose import jwt                           # noqa: E402

token = lambda role, name: {"Authorization": "Bearer " + jwt.encode({"username": name, "role": role}, auth.SECRET_KEY, algorithm="HS256")}   # noqa: E731
ADMIN, KIM, LEE = token("manager", "admin"), token("user", "kim"), token("user", "lee")
ACCT = {"user": "a@ex.test", "smtp_host": "127.0.0.1", "smtp_port": 2525, "smtp_mode": "starttls"}


def backend(project):
    """The backend as the portal starts it for one project."""
    (TMP / "projects" / project).mkdir(parents=True, exist_ok=True)
    os.environ.update(PORTAL_PROJECT=project, PORTAL_PROJECT_DATA=str(TMP / "projects" / project))
    spec = importlib.util.spec_from_file_location(f"main_{project}", HERE.parent / "backend" / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._start_loop = lambda ready: None          # no fetching here
    mod._try_login = lambda a: "ok"
    return mod, TestClient(mod.app)


def test_boxes_are_apart():
    (TMP / "accounts.json").write_text(json.dumps([{"name": "gmail", "user": "admin@ex.test"}]))
    first, f = backend("mail")
    assert first.ACCOUNTS == TMP / "accounts.json" and first.DATA == TMP / "data" and first.SHARED == TMP / "projects" / "mail"
    assert f.get("/api/me", headers=ADMIN).json()["addresses"] == ["admin@ex.test"]
    assert f.get("/api/me", headers=KIM).status_code == 403
    assert f.get("/api/me", headers=ADMIN).json()["further"] is False
    assert f.get("/api/owner", headers=ADMIN).status_code == 403          # the first mailbox has MAIL_OWNER, no other

    kim, k = backend("kim")
    assert kim.ACCOUNTS.parent.parent == TMP / "projects" and kim.DATA.parent == kim.ACCOUNTS.parent
    for who in (ADMIN, KIM):                                              # no owner yet: nobody
        assert k.get("/api/me", headers=who).status_code == 403
    assert k.put("/api/owner", json={"owner": "kim"}, headers=KIM).status_code == 403
    for bad, code in (("kim,lee", 400), ("kim\nlee", 400), (" Gildong Hong ", 200)):
        assert k.put("/api/owner", json={"owner": bad}, headers=ADMIN).status_code == code, bad
    assert k.get("/api/me", headers=token("user", "Gildong Hong")).status_code == 200
    assert k.put("/api/owner", json={"owner": "kim"}, headers=ADMIN).status_code == 200
    assert k.get("/api/me", headers=ADMIN).status_code == 403             # naming shows nothing
    assert k.get("/api/me", headers=LEE).status_code == 403
    assert k.get("/api/me", headers=KIM).json()["addresses"] == []        # none of the first mailbox's
    r = k.put("/api/accounts/gmail", json={**ACCT, "password": "kim-secret", "password_file": "/etc/passwd"}, headers=KIM)
    assert r.status_code == 200, r.text
    kept = json.loads(kim.ACCOUNTS.read_text())[0]["password_file"]
    assert Path(kept) == kim.ACCOUNTS.parent / "secrets" / "gmail"
    assert (kim.ACCOUNTS.parent.stat().st_mode & 0o777) == 0o700
    assert k.put("/api/drafts/0", json={"subject": "kim only"}, headers=KIM).status_code == 200
    assert f.get("/api/drafts", headers=ADMIN).json()["drafts"] == []
    assert not list((TMP / "projects" / "kim").rglob("*.json"))           # nothing a portal sync would carry
    assert k.put("/api/owner", json={"owner": "admin"}, headers=ADMIN).status_code == 409
    assert k.put("/api/manager", json={"manager": "lee"}, headers=KIM).status_code == 200
    assert k.get("/api/me", headers=LEE).status_code == 200 and f.get("/api/me", headers=LEE).status_code == 403
    assert k.get("/api/me", headers=KIM).status_code == 200               # the owner stays
    key = k.post("/api/inbound-key", headers=KIM).json()["key"]
    assert f.post("/api/inbound", content=b"x", headers={"Authorization": f"Bearer {key}"}).status_code == 404

    again, a = backend("kim")                                             # the same project started again
    assert again.ACCOUNTS == kim.ACCOUNTS
    shutil.rmtree(TMP / "projects" / "kim")                               # deleted, made anew under the same name
    new, n = backend("kim")
    assert new.ACCOUNTS != kim.ACCOUNTS and n.get("/api/me", headers=KIM).status_code == 403
    assert json.loads((TMP / "accounts.json").read_text()) == [{"name": "gmail", "user": "admin@ex.test"}]


if __name__ == "__main__":
    test_boxes_are_apart()
    print("ok")
