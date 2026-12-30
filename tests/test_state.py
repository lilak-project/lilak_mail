"""Stage 4 checks: read marks, archive and trash go both ways; drafts. Fake server only.
Run: python tests/test_state.py (or pytest)."""
import atexit
import datetime
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "backend")]
TMP = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, TMP, True)
os.environ["MAIL_DATA_DIR"] = str(TMP / "data")
os.environ.pop("PORTAL_PORT", None)

import lilak_portal_auth as auth               # noqa: E402
from fastapi.testclient import TestClient      # noqa: E402
from jose import jwt                           # noqa: E402

import main                                    # noqa: E402
import sync                                    # noqa: E402
from fake_imap import FakeIMAP                 # noqa: E402

ME = "me@gmail.test"
NOW = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
INBOX = '"\\\\Inbox"'
raw = lambda n: f"From: a{n}@ex.test\r\nTo: {ME}\r\nSubject: mail {n}\r\nMessage-ID: <s{n}@ex.test>\r\n\r\nbody {n}\r\n".encode()   # noqa: E731
mk = lambda n: SimpleNamespace(uid=n, raw=raw(n), labels=[INBOX], flags=set(), date=NOW - datetime.timedelta(hours=n),   # noqa: E731
                               msgid=900 + n, thrid=70 + n)
ALL, BIN = "[Gmail]/All Mail", "[Gmail]/Trash"
IMAP = FakeIMAP({ALL: {"flags": "\\All", "uidvalidity": 1, "msgs": [mk(n) for n in range(1, 7)]},
                 BIN: {"flags": "\\Trash", "uidvalidity": 2, "msgs": []}})
threading.Thread(target=IMAP.serve_forever, daemon=True).start()
ACCT = {"name": "gmail", "user": ME, "login": "tester", "password": "test-only", "imap_ssl": False,
        "imap_host": "127.0.0.1", "imap_port": IMAP.server_address[1]}
(TMP / "accounts.json").write_text(json.dumps([ACCT]))
API = TestClient(main.app)
token = lambda role, name: {"Authorization": "Bearer " + jwt.encode({"username": name, "role": role}, auth.SECRET_KEY, algorithm="HS256")}   # noqa: E731
ADMIN = token("manager", "admin")


def fetch():
    with main._db() as db:
        return sync.sync_account(db, ACCT)


def box(name):
    r = API.get("/api/threads", params={"box": name}, headers=ADMIN)
    assert r.status_code == 200, r.text
    return {t["subject"]: t for t in r.json()["threads"]}


def ids(subject, where="all"):
    t = box(where)[subject]
    got = API.get("/api/thread", params={"account": t["account"], "thread": t["thread"], "box": where}, headers=ADMIN).json()
    return [m["id"] for m in got["messages"]]


def mark(action, subject, where="all", code=200):
    r = API.post("/api/mark", json={"ids": ids(subject, where), "action": action}, headers=ADMIN)
    assert r.status_code == code, (r.status_code, r.text)
    return r


def server(n, folder=ALL):
    return next((m for m in IMAP.folders[folder]["msgs"] if m.raw == raw(n)), None)


fetch()


def test_what_changed_on_the_server_shows_here():
    assert box("inbox")["mail 1"]["unread"] == 1
    server(1).flags.add("\\Seen")                       # read on the phone
    server(2).labels = []                                # archived there
    IMAP.folders[ALL]["msgs"].remove(server(3))          # deleted there
    fetch()
    assert box("inbox")["mail 1"]["unread"] == 0
    assert "mail 2" not in box("inbox") and "mail 2" in box("all")
    assert "mail 3" not in box("all")
    server(2).labels = [INBOX]                           # and back into the inbox
    fetch()
    assert "mail 2" in box("inbox")


def test_reading_here_is_read_there():
    IMAP.log.clear()
    mark("read", "mail 4")
    assert "\\Seen" in server(4).flags and box("all")["mail 4"]["unread"] == 0
    mark("unread", "mail 4")
    assert "\\Seen" not in server(4).flags and box("all")["mail 4"]["unread"] == 1
    fetch()                                              # the fetch agrees, and still opens folders read-only
    assert box("all")["mail 4"]["unread"] == 1
    opened = [c for c, _ in IMAP.log if c in ("SELECT", "EXAMINE")]
    assert opened.count("SELECT") == 2 and "EXAMINE" in opened, opened


def test_a_star_is_gmails_star():
    t = box("all")["mail 4"]
    assert not t["star"]
    at = {"account": t["account"], "thread": t["thread"]}
    assert API.post("/api/mark", json={"thread": at, "action": "star"}, headers=ADMIN).json() == {"done": 1}
    assert API.post("/api/mark", json={"threads": [at, "x"], "action": "star"}, headers=ADMIN).json() == {"done": 1}
    assert API.get("/api/badge", headers=ADMIN).json()["count"] == sum(1 for t in API.get("/api/threads", headers=ADMIN).json()["threads"] if t["unread"])
    assert "\\Flagged" in server(4).flags and box("all")["mail 4"]["star"]
    fetch()
    assert box("all")["mail 4"]["star"]
    API.post("/api/mark", json={"thread": at, "action": "unstar"}, headers=ADMIN)
    assert "\\Flagged" not in server(4).flags and not box("all")["mail 4"]["star"]


def test_archive_and_back():
    mark("archive", "mail 5", "inbox")
    assert server(5).labels == [] and "mail 5" not in box("inbox") and "mail 5" in box("all")
    mark("inbox", "mail 5")
    assert server(5).labels == [INBOX] and "mail 5" in box("inbox")


def test_a_tag_put_on_here_is_a_gmail_label():
    assert sync.mutf7(sync.to_mutf7("Inst/핵물리 & co")) == "Inst/핵물리 & co"
    put = lambda action, label: API.post("/api/mark", json={"ids": ids("mail 5"), "action": action, "label": label}, headers=ADMIN)  # noqa: E731
    assert put("label", "새/태그").status_code == 200
    wire = '"' + sync.to_mutf7("새/태그") + '"'
    assert wire in server(5).labels and box("all")["mail 5"]["tags"] == ["새/태그"]
    assert "새/태그" in API.get("/api/labels", headers=ADMIN).json()["labels"]
    fetch()                                                    # and a fetch reads the same name back
    assert box("all")["mail 5"]["tags"] == ["새/태그"]
    assert put("unlabel", "새/태그").status_code == 200 and wire not in server(5).labels and box("all")["mail 5"]["tags"] == []
    for bad in ("", "\\Inbox", 'a"b', "a//b", "a/ b", "x" * 101, "[Gmail]/Trash", "INBOX"):
        assert put("label", bad).status_code == 400, bad
    c = API.put("/api/tag-colors", json={"label": "새/태그", "color": ["#000000", "#ffffff"]}, headers=ADMIN)
    assert c.json()["tagColors"]["새/태그"] == ["#000000", "#ffffff"] == API.get("/api/me", headers=ADMIN).json()["tagColors"]["새/태그"]
    assert API.put("/api/tag-colors", json={"label": "새/태그", "color": ["red", "#fff"]}, headers=ADMIN).status_code == 400
    assert API.put("/api/tag-colors", json={"label": "새/태그", "color": None}, headers=ADMIN).json()["tagColors"] == {}


def test_trash_is_a_move_and_comes_back():
    n = len(IMAP.folders[ALL]["msgs"])
    mark("trash", "mail 6")
    assert server(6) is None and server(6, BIN) is not None, "지우지 않고 휴지통으로 옮긴다"
    assert len(IMAP.folders[ALL]["msgs"]) == n - 1 and "mail 6" not in box("all")
    fetch()
    assert "mail 6" in box("trash")
    assert all(c != "EXPUNGE" and "\\Deleted" not in a for c, a in IMAP.log), "영구 삭제는 하지 않는다"


def test_when_the_server_says_no_nothing_changes_here():
    IMAP.password = "changed"
    try:
        mark("read", "mail 4", code=502)
    finally:
        IMAP.password = "test-only"
    assert box("all")["mail 4"]["unread"] == 1
    assert API.post("/api/mark", json={"ids": [1], "action": "delete"}, headers=ADMIN).status_code == 400
    assert API.post("/api/mark", json={"ids": ["x"], "action": "read"}, headers=ADMIN).status_code == 400
    for who in (token("manager", "boss"), token("user", "admin"), {}):
        assert API.post("/api/mark", json={"ids": [1], "action": "read"}, headers=who).status_code in (401, 403)


def test_drafts_stay_until_sent_or_thrown_away():
    d = {"from": ME, "to": "a@ex.test", "subject": "초안 제목", "text": "쓰던 글", "own": [], "keep": [], "secret": "x"}
    did = API.put("/api/drafts/0", json=d, headers=ADMIN).json()["id"]
    assert API.put(f"/api/drafts/{did}", json={**d, "text": "고친 글"}, headers=ADMIN).json() == {"id": did}
    row = API.get("/api/drafts", headers=ADMIN).json()["drafts"]
    assert [(x["id"], x["subject"], x["snippet"], x["who"]) for x in row] == [(did, "초안 제목", "고친 글", "admin")]
    got = API.get(f"/api/drafts/{did}", headers=ADMIN).json()
    assert got["text"] == "고친 글" and "secret" not in got, "양식에 없는 것은 저장하지 않는다"
    for who in (token("manager", "boss"), {}):
        assert API.get("/api/drafts", headers=who).status_code in (401, 403)
        assert API.put("/api/drafts/0", json=d, headers=who).status_code in (401, 403)
    API.put(f"/api/drafts/{did}", json={**d, "reply_to": 7}, headers=ADMIN)
    row = API.get("/api/drafts", headers=ADMIN).json()["drafts"][0]
    assert (row["reply_to"], row["forward_of"]) == (7, 0), "답장을 다시 누르면 이것으로 찾는다"
    assert API.delete(f"/api/drafts/{did}", headers=ADMIN).json() == {"deleted": True}
    assert API.get(f"/api/drafts/{did}", headers=ADMIN).status_code == 404
    assert API.put(f"/api/drafts/{did}", json=d, headers=ADMIN).status_code == 404
    assert API.get("/api/drafts", headers=ADMIN).json() == {"drafts": []}


def test_a_favourite_is_ours_alone():
    t = box("all")["mail 4"]
    at = {"account": t["account"], "thread": t["thread"]}
    assert not t["fav"]
    assert API.post("/api/fav", json={**at, "on": True}, headers=ADMIN).json() == {"fav": True}
    fetch()
    assert box("all")["mail 4"]["fav"] and "\\Flagged" not in server(4).flags     # nothing went to the server
    API.post("/api/fav", json={**at, "on": False}, headers=ADMIN)
    assert not box("all")["mail 4"]["fav"]
    assert API.post("/api/fav", json={"on": True}, headers=ADMIN).status_code == 400
    assert API.post("/api/fav", json={**at, "on": True}).status_code in (401, 403)


def test_a_conversation_keeps_links_of_its_own():
    found = API.get("/api/linkable?q=mail 4", headers=ADMIN).json()["items"]
    rid = next(x["id"] for x in found if x["label"] == "mail 4")
    one = {"svc": "note", "proj": "note", "id": "n1", "label": "a note"}
    assert API.get(f"/api/linked?id={rid}", headers=ADMIN).json() == {"linked": []}
    assert API.put("/api/linked", json={"id": rid, "linked": [one]}, headers=ADMIN).json() == {"linked": [one]}
    assert API.get(f"/api/linked?id={rid}", headers=ADMIN).json() == {"linked": [one]}
    API.put("/api/linked", json={"id": rid, "linked": []}, headers=ADMIN)
    assert not list((main.SHARED / "linked").glob("*.json"))
    assert API.get("/api/linked?id=none:1", headers=ADMIN).status_code == 404
    assert API.put("/api/linked", json={"id": rid, "linked": [{}]}, headers=ADMIN).status_code == 400
    assert API.get("/api/linkable").status_code in (401, 403)


def test_drafts_and_favourites_are_files_portal_sync_can_carry():
    """One small file each under SHARED, no database there, nothing of them left in the mail DB."""
    import sqlite3
    did = API.put("/api/drafts/0", json={"from": ME, "to": "kim@ex.test", "subject": "s", "text": "t"}, headers=ADMIN).json()["id"]
    other = API.put("/api/drafts/0", json={"from": ME, "to": "", "subject": "", "text": ""}, headers=ADMIN).json()["id"]
    assert did != other and (main.SHARED / "drafts" / f"{did}.json").is_file()
    rec = json.loads((main.SHARED / "drafts" / f"{did}.json").read_text())
    assert rec["updatedAt"] and API.get("/api/drafts", headers=ADMIN).json()["drafts"][0]["date"]     # what sync merges by
    assert not [f for f in main.SHARED.rglob("*") if f.suffix in (".db", ".sqlite")]
    for bad in ("a.b", "A" * 3, "x" * 17, "..x"):              # an id is never a path
        assert API.get(f"/api/drafts/{bad}", headers=ADMIN).status_code == 404
    # a file half-merged by a sync is passed over, not an error
    (main.SHARED / "drafts" / "broken.json").write_text("{not json")
    assert {d["id"] for d in API.get("/api/drafts", headers=ADMIN).json()["drafts"]} == {did, other}
    for x in (did, other):
        API.delete(f"/api/drafts/{x}", headers=ADMIN)
    (main.SHARED / "drafts" / "broken.json").unlink()
    # a mail DB from before: its drafts and favourites move out once, and the tables go
    t = box("all")["mail 4"]
    db = sqlite3.connect(main.DATA / "mail.db")
    db.executescript("CREATE TABLE draft(id INTEGER PRIMARY KEY, updated TEXT NOT NULL, who TEXT, data TEXT NOT NULL);"
                     "CREATE TABLE fav(account TEXT NOT NULL, thread TEXT NOT NULL, PRIMARY KEY(account, thread));")
    db.execute("INSERT INTO draft VALUES(7, '2026-01-01T00:00:00Z', 'admin', ?)", ('{"subject": "옛 글", "text": "x"}',))
    db.execute("INSERT INTO fav VALUES(?, ?)", (t["account"], t["thread"]))
    db.commit()
    db.close()
    main.move_out()
    main.move_out()                                           # again: nothing to do, nothing lost
    assert API.get("/api/drafts/7", headers=ADMIN).json()["subject"] == "옛 글" and box("all")["mail 4"]["fav"]
    db = sqlite3.connect(main.DATA / "mail.db")
    assert not db.execute("SELECT name FROM sqlite_master WHERE name IN ('draft','fav')").fetchall()
    db.close()
    API.delete("/api/drafts/7", headers=ADMIN)
    API.post("/api/fav", json={"account": t["account"], "thread": t["thread"], "on": False}, headers=ADMIN)


def test_a_locked_folder_is_left_alone():
    """The mark file missing (the encrypted folder not opened): refused with the reason, and nothing is made."""
    mark = TMP / "mark"
    was, main.MARK, data = main.MARK, str(mark), main.DATA
    main.DATA = TMP / "empty"                                  # what an unopened mount point looks like
    try:
        for call in (lambda: API.get("/api/me", headers=ADMIN), lambda: API.get("/api/threads", headers=ADMIN),
                     lambda: API.put("/api/manager", json={"manager": "x"}, headers=ADMIN),
                     lambda: API.put("/api/drafts/0", json={"text": "t"}, headers=ADMIN)):
            got = call()
            assert got.status_code == 503 and "잠겨" in got.json()["detail"]
        main._audit("admin", "x")
        try:
            main.move_out()
            raise AssertionError("opened a locked folder")
        except main.HTTPException:
            pass
        assert not main.DATA.exists(), "nothing made in the locked place"
        mark.write_text("")
        main.DATA = data
        assert API.get("/api/me", headers=ADMIN).status_code == 200
    finally:
        main.MARK, main.DATA = was, data


def test_tag_colours_come_from_a_file():
    f = main.SHARED / "tag-colors.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('{"a/b": ["#000", "#fff"]}')
    assert API.get("/api/me", headers=ADMIN).json()["tagColors"] == {"a/b": ["#000", "#fff"]}
    f.write_text("{half")                                      # a sync caught mid-write: no colours, no error
    assert API.get("/api/me", headers=ADMIN).json()["tagColors"] == {}
    f.unlink()


def test_accounts_are_set_on_the_screen_and_a_password_never_comes_back():
    was = main.ACCOUNTS.read_text()
    try:
        new = {"user": "x@work.test", "login": "x", "from_name": "X", "smtp_host": "127.0.0.1", "smtp_port": 1, "smtp_mode": "starttls"}
        r = API.put("/api/accounts/second", json={**new, "password": "s3cret-pw"}, headers=ADMIN).json()
        f = main.ACCOUNTS.parent / "secrets" / "second"
        assert f.read_text() == "s3cret-pw\n" and f.stat().st_mode & 0o777 == 0o600
        assert r["has_password"] and r["login_test"] not in (None, "ok")            # nothing listens on port 1: tried once, told
        assert "s3cret" not in json.dumps(r) + API.get("/api/accounts", headers=ADMIN).text + (main.DATA / "audit.log").read_text()
        saved = next(a for a in json.loads(main.ACCOUNTS.read_text()) if a["name"] == "second")
        assert saved["send_only"] and "password" not in saved and main.ACCOUNTS.stat().st_mode & 0o777 == 0o600
        assert API.put("/api/accounts/second", json=new, headers=ADMIN).json()["login_test"] is None   # no password: no login tried
        assert f.read_text() == "s3cret-pw\n"                                       # and the kept one stays
        # where it logs in changed and no password came with it: the kept one must not go to the new server
        for k, v in (("smtp_host", "other.test"), ("login", "y"), ("user", "y@work.test"), ("smtp_port", 2)):
            assert API.put("/api/accounts/second", json={**new, k: v}, headers=ADMIN).status_code == 400, k
        assert json.loads(main.ACCOUNTS.read_text())[-1]["smtp_host"] == "127.0.0.1"
        assert API.put("/api/accounts/second", json={**new, "smtp_host": "localhost", "password": "pw2"}, headers=ADMIN).status_code == 200
        assert f.read_text() == "pw2\n" and API.put("/api/accounts/second", json={**new, "password": " pw"}, headers=ADMIN).status_code == 400
        API.put("/api/accounts/second", json={**new, "password": "s3cret-pw"}, headers=ADMIN)
        good = main.ACCOUNTS.read_text()
        main.ACCOUNTS.write_text("[{half")                       # unreadable for a moment: a save is refused, not written over it
        assert API.put("/api/accounts/second", json=new, headers=ADMIN).status_code == 503
        assert API.delete("/api/accounts/second", headers=ADMIN).status_code == 503 and main.ACCOUNTS.read_text() == "[{half"
        main.ACCOUNTS.write_text(good)
        for bad in ({**new, "smtp_host": "a b"}, {**new, "smtp_mode": "plain"}, {**new, "user": "nobody"}, {**new, "password": "a\nb"}):
            assert API.put("/api/accounts/second", json=bad, headers=ADMIN).status_code == 400
        assert API.put("/api/accounts/No..", json=new, headers=ADMIN).status_code == 400
        assert API.delete("/api/accounts/second", headers=ADMIN).json() == {"removed": 0} and not f.exists()
        assert "second" not in API.get("/api/accounts", headers=ADMIN).text
        assert API.delete("/api/accounts/second", headers=ADMIN).status_code == 404
    finally:
        main.ACCOUNTS.write_text(was)


def test_the_mail_server_must_prove_who_it_is():
    import imaplib
    import ssl
    seen = {}

    class Stop(Exception):
        pass

    def fake(host, port, **kw):
        seen.update(kw)
        raise Stop
    was, imaplib.IMAP4_SSL = imaplib.IMAP4_SSL, fake
    try:
        sync.connect({"imap_host": "imap.example.com", "user": "u", "password_file": "/nonexistent"})
    except Stop:
        pass
    finally:
        imaplib.IMAP4_SSL = was
    ctx = seen["ssl_context"]
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_mail_handed_to_us_straight_is_kept_and_handled_here():
    """No key file: shut. A wrong key: 401. The right one stores the mail once; reading, a tag and the
    trash work on it without any mail server (the fake one sees nothing), and nothing is deleted."""
    post = lambda key, body, **h: API.post("/api/inbound", content=body, headers={"Authorization": "Bearer " + key, **h})   # noqa: E731
    one = b"From: far@ex.test\r\nTo: me@own.test\r\nSubject: straight\r\nMessage-ID: <d1@ex.test>\r\n\r\nhello\r\n"
    assert post("x", one).status_code == 404
    assert API.post("/api/inbound-key", headers=token("manager", "someone")).status_code == 403
    key = API.post("/api/inbound-key", headers=ADMIN).json()["key"]
    assert (main.IN_KEY.stat().st_mode & 0o777) == 0o600 and API.get("/api/me", headers=ADMIN).json()["inbound"]
    assert post("wrong", one).status_code == 401 and post("", one).status_code == 401
    assert post(key, b"").status_code == 400
    assert post(key, one, **{"X-Rcpt": "hidden@own.test"}).json() == {"new": True}
    assert post(key, one).json() == {"new": False}                      # the sender tried again
    t = box("inbox")["straight"]
    assert t["account"] == "direct" and t["unread"] == 1
    assert "straight" in {x["subject"] for x in API.get("/api/threads", params={"addr": "hidden@own.test"}, headers=ADMIN).json()["threads"]}
    was = len(IMAP.log)
    i = ids("straight", "inbox")
    for body in ({"action": "read"}, {"action": "label", "label": "own/새것"}, {"action": "trash"}):
        assert API.post("/api/mark", json={"ids": i, **body}, headers=ADMIN).status_code == 200
    assert "straight" not in box("inbox") and box("trash")["straight"]["unread"] == 0
    assert API.post("/api/mark", json={"ids": i, "action": "inbox"}, headers=ADMIN).status_code == 200
    assert box("inbox")["straight"]["tags"] == ["own/새것"] and "straight" not in box("trash")
    assert not [c for c in IMAP.log[was:] if "STORE" in c[0]]          # the fetch loop may look; nothing is changed
    assert API.delete("/api/inbound-key", headers=ADMIN).status_code == 200 and post(key, one).status_code == 404


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
