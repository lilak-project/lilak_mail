"""Stage 1 checks, against the fake server only. Run: python tests/test_sync.py (or pytest)."""
import base64
import datetime
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "backend")]
import sync                                     # noqa: E402
from fake_imap import FakeIMAP                  # noqa: E402

NOW = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
ALL = "[Gmail]/All Mail"                        # a space in the name: it must be quoted on the wire
KOREAN_LABEL = "연구/출장"
WRITES = {"SELECT", "STORE", "UID STORE", "APPEND", "EXPUNGE", "UID EXPUNGE", "COPY", "UID COPY",
          "MOVE", "UID MOVE", "DELETE", "CREATE", "RENAME", "CLOSE"}


def to_mutf7(s):
    return "&" + base64.b64encode(s.encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-"


def mail(uid, days_ago=1, seen=False, subject=None, body="본문"):
    m = EmailMessage()
    m["From"] = "보내는 사람 <a@example.com>"
    m["To"] = "me@example.com"
    m["Subject"] = subject or f"시험 메일 {uid}"
    m["Message-ID"] = f"<m{uid}@example.com>"
    m.set_content(body)
    return SimpleNamespace(uid=uid, raw=m.as_bytes(), flags={"\\Seen"} if seen else set(),
                           date=NOW - datetime.timedelta(days=days_ago), msgid=10**19 + uid, thrid=7000 + uid,
                           labels=['"\\\\Inbox"', "Work", f'"{to_mutf7(KOREAN_LABEL)}"', '"a (b) \\"c\\""'])


def server(n=130, delay=0.0):
    msgs = [mail(u, days_ago=200) for u in range(1, 6)]                  # older than 90 days
    msgs += [mail(u, days_ago=u % 80, seen=u % 3 == 0) for u in range(6, 6 + n)]
    # a body that looks like server answers, and a header that does not parse cleanly
    msgs[10].raw = msgs[10].raw + b"\r\n* 5 FETCH (UID 999 FLAGS (\\Seen))\r\n)\r\nA1 OK done\r\n"
    msgs[11].raw = b"Subject: =?utf-8?B?!!!?=\r\nFrom: <<>>\r\n\xff\xfe: x\r\n\r\nbody\r\n"
    folders = {ALL: {"flags": "\\All", "uidvalidity": 11, "msgs": msgs},
               "[Gmail]/Trash": {"flags": "\\Trash", "uidvalidity": 12, "msgs": [mail(1), mail(2)]},
               "[Gmail]/Spam": {"flags": "\\Junk", "uidvalidity": 13, "msgs": [mail(1, days_ago=200)]},   # only old mail
               "INBOX": {"flags": "", "uidvalidity": 14, "msgs": [mail(1)]}}
    srv = FakeIMAP(folders, fetch_delay=delay)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    acct = {"name": "t", "user": srv.user, "password": srv.password, "imap_ssl": False,
            "imap_host": "127.0.0.1", "imap_port": srv.server_address[1]}
    return srv, acct


def flags_of(srv):
    return {(n, m.uid): frozenset(m.flags) for n, f in srv.folders.items() for m in f["msgs"]}


def assert_read_only(srv, before):
    assert flags_of(srv) == before, "서버의 읽음 표시가 바뀌었다"
    assert not [c for c, _ in srv.log if c in WRITES], "서버에 쓰는 명령을 보냈다"
    assert all("BODY.PEEK[" in a for c, a in srv.log if c == "UID FETCH" and "BODY" in a), "PEEK 없이 본문을 받았다"
    assert any(c == "EXAMINE" for c, _ in srv.log)


def uids(db, folder=ALL):
    return [u for (u,) in db.execute("SELECT uid FROM message WHERE folder=? ORDER BY uid", (folder,))]


def test_backfill_then_new_only():
    srv, acct = server()
    before = flags_of(srv)
    with tempfile.TemporaryDirectory() as tmp:
        db = sync.open_db(Path(tmp) / "d" / "mail.db")
        assert oct(os.stat(Path(tmp) / "d" / "mail.db").st_mode & 0o777) == "0o600"
        assert sync.sync_account(db, acct) == {"all": 130, "trash": 2, "junk": 0}
        assert uids(db) == list(range(6, 136)), "최근 90일만, 빠짐·겹침 없이"
        assert db.execute("SELECT count(*) FROM message WHERE folder='INBOX'").fetchone()[0] == 0
        row = db.execute("SELECT subject, sender, labels, gm_msgid, flags, internaldate, raw FROM message "
                         "WHERE folder=? AND uid=9", (ALL,)).fetchone()
        assert row[0] == "시험 메일 9" and row[1].startswith("보내는 사람")
        assert json.loads(row[2]) == ["\\Inbox", "Work", KOREAN_LABEL, 'a (b) "c"']
        assert row[3] == str(10**19 + 9) and row[4] == "\\Seen" and row[5].endswith("Z")
        assert row[6] == srv.folders[ALL]["msgs"][8].raw, "원문이 그대로 저장돼야 한다"
        for i in (10, 11):                      # the tricky two are stored whole too
            m = srv.folders[ALL]["msgs"][i]
            assert db.execute("SELECT raw FROM message WHERE folder=? AND uid=?", (ALL, m.uid)).fetchone()[0] == m.raw
        assert sync.sync_account(db, acct) == {"all": 0, "trash": 0, "junk": 0}, "다시 돌리면 새로 받는 것이 없다"
        # new mail arrives; one carries an old date (it still counts: it is new to the folder)
        srv.folders[ALL]["msgs"] += [mail(136), mail(137, days_ago=400), mail(138)]
        before = flags_of(srv)
        assert sync.sync_account(db, acct) == {"all": 3, "trash": 0, "junk": 0}, "옛 메일을 새 메일로 받지 않는다"
        assert uids(db) == list(range(6, 139))
        assert sync.header_counts(db)[0] == 135
    assert_read_only(srv, before)
    srv.shutdown()


def test_uidvalidity_change_resyncs():
    srv, acct = server(n=20)
    with tempfile.TemporaryDirectory() as tmp:
        db = sync.open_db(Path(tmp) / "mail.db")
        sync.sync_account(db, acct)
        box = srv.folders[ALL]
        box["uidvalidity"] = 99
        box["msgs"] = [mail(u) for u in (501, 502, 503)]
        assert sync.sync_account(db, acct)["all"] == 3
        assert uids(db) == [501, 502, 503], "옛 UID로 저장한 것은 남지 않는다"
    srv.shutdown()


def test_kill_and_resume():
    srv, acct = server(delay=0.4)               # 130 mails = three fetches
    before = flags_of(srv)
    with tempfile.TemporaryDirectory() as tmp:
        accounts, dbp = Path(tmp) / "accounts.json", Path(tmp) / "mail.db"
        accounts.write_text(json.dumps([acct]))
        cmd = [sys.executable, str(HERE.parent / "backend" / "sync.py"), "--accounts", str(accounts), "--db", str(dbp)]

        def count():
            try:
                c = sqlite3.connect(dbp)
                n = c.execute("SELECT count(*), count(DISTINCT uid) FROM message WHERE folder=?", (ALL,)).fetchone()
                c.close()
                return n
            except sqlite3.Error:
                return (0, 0)

        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
        deadline = time.time() + 20
        while count()[0] == 0 and time.time() < deadline:
            time.sleep(0.02)
        p.send_signal(signal.SIGKILL)           # in the middle: one batch is in, the rest is not
        p.wait()
        part = count()[0]
        assert 0 < part < 130, f"중간에 죽여야 하는데 {part}통"
        out = subprocess.run(cmd, capture_output=True, text=True)
        assert out.returncode == 0, out.stdout + out.stderr
        assert "시험" not in out.stdout and "example.com" not in out.stdout, "출력에 메일 내용이 있으면 안 된다"
        assert count() == (130, 130), "누락도 중복도 없어야 한다"
    assert_read_only(srv, before)
    srv.shutdown()


def test_no_plaintext_to_a_real_server():
    for acct in ({"imap_host": "imap.example.com", "imap_ssl": False, "user": "u", "password": "x"},
                 {"imap_host": "imap.example.com", "user": "u", "password": "x"}):
        try:
            sync._password(acct) if acct.get("imap_ssl", True) else sync.connect(acct)
        except ValueError:
            continue
        raise AssertionError("거절해야 한다")


def test_names():
    assert sync.mutf7(to_mutf7(KOREAN_LABEL)) == KOREAN_LABEL and sync.mutf7("a &- b") == "a & b"
    assert sync._set([1, 2, 3, 7, 9, 10]) == "1:3,7,9:10" and sync._set([]) == ""


def test_an_older_file_gets_raw_moved_to_the_end():
    import sqlite3
    import tempfile
    f = Path(tempfile.mkdtemp()) / "old.db"
    db = sqlite3.connect(f)
    db.execute("CREATE TABLE message(id INTEGER PRIMARY KEY, account TEXT NOT NULL, folder TEXT NOT NULL, uid INTEGER NOT NULL, "
               "gm_msgid TEXT, gm_thrid TEXT, labels TEXT, flags TEXT, internaldate TEXT, size INTEGER, message_id TEXT, "
               "in_reply_to TEXT, refs TEXT, subject TEXT, sender TEXT, recipients TEXT, cc TEXT, date TEXT, raw BLOB NOT NULL, "
               "from_addr TEXT, rcpt TEXT, body_text TEXT, has_attach INTEGER, thread TEXT, pv INTEGER, UNIQUE(account, folder, uid))")
    db.execute("INSERT INTO message(id, account, folder, uid, subject, raw, body_text, thread, pv) VALUES (7,'a','f',3,'s',?,'words here','t',1)",
               (b"x" * 50000,))
    db.commit()
    db.close()
    db = sync.open_db(f)
    assert [r[1] for r in db.execute("PRAGMA table_info(message)")][-1] == "raw"
    assert db.execute("SELECT id, uid, subject, length(raw), body_text, thread, pv FROM message").fetchall() == [(7, 3, "s", 50000, "words here", "t", 1)]
    db.execute("INSERT INTO message(account, folder, uid, subject, raw, body_text) VALUES ('a','f',4,'새 제목',x'00','찾을 낱말')")
    db.commit()
    assert db.execute("SELECT rowid FROM fts WHERE fts MATCH '\"찾을 낱말\"'").fetchall() == [(8,)], "검색 색인과 트리거가 그대로"
    assert sync.open_db(f).execute("SELECT count(*) FROM message").fetchone() == (2,)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
