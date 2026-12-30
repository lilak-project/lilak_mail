"""Stage 3 checks: sending. Fake servers only; nothing leaves this computer.
Run: python tests/test_send.py (or pytest)."""
import atexit
import base64
import datetime
import email
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from email.header import decode_header, make_header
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
import send                                    # noqa: E402
import sync                                    # noqa: E402
from fake_imap import FakeIMAP                 # noqa: E402
from fake_smtp import FakeSMTP                 # noqa: E402

ME, WORK = "me@gmail.test", "me@work.test"
NOW = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
crlf = lambda s: s.replace("\n", "\r\n").encode()   # noqa: E731
MAILS = {
    1: crlf(f"From: Kim <kim@ex.test>\nTo: {WORK}\nCc: lee@ex.test, {ME}\nSubject: =?utf-8?B?{base64.b64encode('회의 안내'.encode()).decode()}?=\n"
            "Message-ID: <a1@ex.test>\nReferences: <a0@ex.test>\nDate: Mon, 21 Dec 2026 10:00:00 +0900\n\n첫 줄\n둘째 줄\n"),
    2: crlf(f"From: NAS notice <{WORK}>\nTo: park@ex.test\nSubject: mine\nMessage-ID: <a2@ex.test>\n"
            "Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\nbody\n"
            "--B\nContent-Type: application/pdf\nContent-Disposition: attachment; filename=\"a.pdf\"\nContent-Transfer-Encoding: base64\n\nUERG\n--B--\n"),
}
mk = lambda u: SimpleNamespace(uid=u, raw=MAILS[u], labels=['"\\\\Inbox"'], flags=set(), date=NOW, msgid=900 + u, thrid=70 + u)   # noqa: E731
IMAP = FakeIMAP({"[Gmail]/All Mail": {"flags": "\\All", "uidvalidity": 1, "msgs": [mk(1), mk(2)]},
                 "[Gmail]/Sent Mail": {"flags": "\\Sent", "uidvalidity": 3, "msgs": []}})
GM, IB = FakeSMTP(), FakeSMTP()
for srv in (IMAP, GM, IB):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
ACCTS = [{"name": "gmail", "user": ME, "login": "tester", "password": "test-only", "imap_ssl": False, "imap_host": "127.0.0.1",
          "imap_port": IMAP.server_address[1], "smtp_host": "127.0.0.1", "smtp_port": GM.server_address[1], "smtp_mode": "plain"},
         {"name": "work", "user": WORK, "from_name": "홍길동", "login": "tester", "password": "test-only", "send_only": True,
          "smtp_host": "127.0.0.1", "smtp_port": IB.server_address[1], "smtp_mode": "plain"}]
(TMP / "accounts.json").write_text(json.dumps(ACCTS))
with main._db() as _d:
    sync.sync_account(_d, ACCTS[0])
main.DELAY = 0.3
API = TestClient(main.app)                      # no lifespan: nothing runs in the background but the send timers


def token(role, name):
    return {"Authorization": "Bearer " + jwt.encode({"username": name, "role": role}, auth.SECRET_KEY, algorithm="HS256")}


ADMIN = token("manager", "admin")


def post(body, code=202, headers=ADMIN):
    r = API.post("/api/send", json=body, headers=headers)
    assert r.status_code == code, (r.status_code, r.text)
    return r.json()


def state(oid, want=None, wait=5.0):
    end = time.time() + wait
    while True:
        got = API.get(f"/api/outbox/{oid}", headers=ADMIN).json()
        if got["state"] not in ("queued", "sending") or time.time() > end or want == got["state"]:
            return got
        time.sleep(0.05)


def mid_of(n):
    with main._db() as db:
        return db.execute("SELECT id FROM message WHERE message_id=?", (f"<a{n}@ex.test>",)).fetchone()[0]


def test_reply_goes_out_from_the_address_it_came_to():
    c = API.get("/api/compose", params={"mid": mid_of(1), "mode": "all"}, headers=ADMIN).json()
    assert c["from"] == WORK, "WORK 주소로 온 메일은 WORK 주소로 답한다"
    assert c["to"] == "Kim <kim@ex.test>" and c["cc"] == "lee@ex.test", (c["to"], c["cc"])   # my own addresses left out
    assert c["subject"] == "Re: 회의 안내" and "> 첫 줄\n> 둘째 줄" in c["text"]
    n_ib, n_sent = len(IB.mails), len(IMAP.folders["[Gmail]/Sent Mail"]["msgs"])
    got = post({**c, "bcc": "hidden@ex.test", "text": "답장 본문 한글\n" + c["text"],
                "files": [{"name": "../보고.txt", "type": "text/html", "data": base64.b64encode(b"<b>x</b>").decode()}]})
    assert state(got["id"])["state"] == "sent"
    assert len(IB.mails) == n_ib + 1 and not GM.mails, "WORK 주소는 WORK 서버로만"
    sender, rcpt, raw = IB.mails[-1]
    assert sender == WORK and sorted(rcpt) == ["hidden@ex.test", "kim@ex.test", "lee@ex.test"]
    m = email.message_from_bytes(raw)
    assert m["Bcc"] is None and b"hidden@ex.test" not in raw, "숨은 참조는 편지에 적지 않는다"
    assert m["In-Reply-To"] == "<a1@ex.test>" and m["References"].split() == ["<a0@ex.test>", "<a1@ex.test>"]
    assert str(make_header(decode_header(m["Subject"]))) == "Re: 회의 안내"
    assert str(make_header(decode_header(m["From"]))) == f"홍길동 <{WORK}>", "이름은 설정에 적은 것만 (지난 메일에서 짐작하지 않는다)"
    parts = [p for p in m.walk() if not p.is_multipart()]
    assert "답장 본문 한글" in parts[0].get_payload(decode=True).decode()
    assert parts[1].get_content_type() == "application/octet-stream" and "/" not in parts[1].get_filename()
    kept = IMAP.folders["[Gmail]/Sent Mail"]["msgs"]
    assert len(kept) == n_sent + 1 and kept[-1].flags == {"\\Seen"} and kept[-1].raw.startswith(b"Bcc: hidden@ex.test\r\n")
    with main._db() as db:                      # nothing of the mail is left in the outbox
        assert db.execute("SELECT length(raw), length(kept) FROM outbox WHERE id=?", (got["id"],)).fetchone() == (0, 0)


def test_gmail_address_goes_through_gmail_and_forward_carries_the_file():
    c = API.get("/api/compose", params={"mid": mid_of(2), "mode": "forward"}, headers=ADMIN).json()
    assert c["subject"] == "Fwd: mine" and [f["name"] for f in c["files"]] == ["a.pdf"] and "body" in c["text"]
    n_ib, n_sent = len(IB.mails), len(IMAP.folders["[Gmail]/Sent Mail"]["msgs"])
    got = post({"from": ME, "to": "Park <park@ex.test>", "subject": c["subject"], "text": c["text"],
                "forward_of": c["forward_of"], "forward_files": [c["files"][0]["n"]]})
    assert state(got["id"])["state"] == "sent" and len(GM.mails) == 1 and len(IB.mails) == n_ib
    m = email.message_from_bytes(GM.mails[-1][2])
    assert [p.get_filename() for p in m.walk() if p.get_filename()] == ["a.pdf"]
    assert next(p for p in m.walk() if p.get_filename()).get_payload(decode=True) == b"PDF"
    assert len(IMAP.folders["[Gmail]/Sent Mail"]["msgs"]) == n_sent, "Gmail은 스스로 보낸편지함에 넣는다"


def test_called_back_mail_never_goes():
    n = len(GM.mails) + len(IB.mails)
    main.DELAY = 1.0
    try:
        got = post({"from": ME, "to": "a@ex.test", "subject": "s", "text": "t"})
        assert API.delete(f"/api/outbox/{got['id']}", headers=ADMIN).json() == {"cancelled": True}
        time.sleep(1.4)
    finally:
        main.DELAY = 0.3
    assert state(got["id"])["state"] == "cancelled" and len(GM.mails) + len(IB.mails) == n
    assert API.delete(f"/api/outbox/{got['id']}", headers=ADMIN).json() == {"cancelled": False}


def test_headers_cannot_be_smuggled_in():
    n = len(GM.mails)
    got = post({"from": ME, "to": "a@ex.test", "subject": "hi\r\nBcc: evil@ex.test\r\n\r\nbody", "text": "t"})
    assert state(got["id"])["state"] == "sent" and GM.mails[-1][1] == ["a@ex.test"]
    m = email.message_from_bytes(GM.mails[-1][2])
    assert m["Bcc"] is None and "evil" in m["Subject"], "제목은 한 줄로 눌러 담는다"
    for bad in ({"to": "a@ex.test\r\nBcc: evil@ex.test"}, {"to": "not an address"}, {"to": ""}, {"to": "a@ex.test", "from": "other@ex.test"},
                {"to": "a@ex.test", "files": [{"name": "x", "data": "!!!"}]}, {"to": "a@ex.test", "reply_to": 99999},
                {"to": ", ".join(f"u{i}@ex.test" for i in range(send.MAX_RCPT + 1))}):
        post({"from": ME, "subject": "s", "text": "t", **bad}, code=400)
    assert len(GM.mails) == n + 1


def test_only_the_two_accounts_may_send():
    for who in (token("user", "admin"), token("manager", "boss"), {}):
        r = API.post("/api/send", json={"from": ME, "to": "a@ex.test", "subject": "s", "text": "t"}, headers=who)
        assert r.status_code in (401, 403), r.status_code
        assert API.get("/api/compose", headers=who).status_code in (401, 403)


def test_a_refusal_is_said_and_not_tried_again():
    n, logins = len(GM.mails), GM.logins
    GM.refuse = {"gone@ex.test"}
    got = post({"from": ME, "to": "ok@ex.test, gone@ex.test", "subject": "s", "text": "t"})
    st = state(got["id"])
    GM.refuse = set()
    assert st["state"] == "failed" and st["error"] == "SMTPRecipientsRefused", st
    time.sleep(0.6)
    assert len(GM.mails) == n and GM.logins == logins + 1, "한 사람이라도 거절되면 아무에게도 가지 않고, 다시 시도하지 않는다"


def test_a_broken_line_is_unknown_and_a_restart_never_sends_twice():
    n, logins = len(GM.mails), GM.logins
    GM.drop = True
    got = post({"from": ME, "to": "a@ex.test", "subject": "s", "text": "t"})
    st = state(got["id"])
    GM.drop = False
    assert st["state"] == "unknown", st            # it may have gone: not "failed", and not sent again
    with main._db() as db:                          # the service died mid-send, and one mail was still waiting
        db.execute("UPDATE outbox SET state='sending' WHERE id=?", (got["id"],))
        raw, _, kept = send.build(("", ME), [("", "late@ex.test")], [], [], "late", "t")
        late = db.execute("INSERT INTO outbox(created, send_at, state, account, rcpt, raw, kept) VALUES ('x', ?, 'queued', 'gmail', ?, ?, ?)",
                          (time.time(), json.dumps(["late@ex.test"]), raw, kept)).lastrowid
        db.commit()
    main.resume()
    assert state(late)["state"] == "sent" and state(got["id"])["state"] == "unknown"
    assert len(GM.mails) == n + 1 and GM.mails[-1][1] == ["late@ex.test"] and GM.logins == logins + 2


def test_no_plain_password_leaves_this_computer():
    for acct in ({**ACCTS[1], "smtp_host": "smtp.ex.test"}, {**ACCTS[0], "imap_host": "imap.ex.test"}):
        try:
            sync._password(acct)
            raise AssertionError("설정 파일의 비밀번호를 바깥 서버에 쓰려 했다")
        except ValueError:
            pass


def test_an_address_of_our_own_keeps_its_sent_copy_here():
    """Sent from an account marked `local`: the copy goes into this host's own store (the Sent box), not
    Gmail's. The same mail then handed in (it was to ourselves) is that one mail, back in the inbox, unread."""
    own = "me@own.test"
    (TMP / "accounts.json").write_text(json.dumps(ACCTS + [{**ACCTS[1], "name": "own", "user": own, "local": True}]))
    try:
        n_sent = len(IMAP.folders["[Gmail]/Sent Mail"]["msgs"])
        got = post({"from": own, "to": own, "subject": "to myself", "text": "x"})
        assert state(got["id"]) == {**state(got["id"]), "state": "sent", "error": None}
        assert IB.mails[-1][0] == own and len(IMAP.folders["[Gmail]/Sent Mail"]["msgs"]) == n_sent
        box = lambda b: [t for t in API.get("/api/threads", params={"box": b}, headers=ADMIN).json()["threads"] if t["subject"] == "to myself"]   # noqa: E731
        assert [(t["account"], t["unread"]) for t in box("sent")] == [("direct", 0)] and not box("inbox")
        with main._db() as db:
            assert sync.take(db, IB.mails[-1][2]) is False
        assert [(t["unread"], t["kind"]) for t in box("inbox")] == [(1, "to")] and len(box("sent")) == 1
    finally:
        (TMP / "accounts.json").write_text(json.dumps(ACCTS))


def test_no_copy_is_put_in_a_box_the_mail_is_written_to():
    put = []
    real = main.send.deliver, main.send.keep_copy
    main.send.deliver = lambda *a: None
    main.send.keep_copy = lambda box, raw: put.append(box["user"])
    try:
        for to, copies in ((ME.upper(), 0), ("park@ex.test", 1)):
            put.clear()
            got = API.post("/api/send", json={"from": WORK, "to": to, "subject": "s", "text": "t"}, headers=ADMIN)
            assert got.status_code == 202, got.text
            assert state(got.json()["id"])["state"] == "sent"
            time.sleep(0.3)
            assert len(put) == copies, (to, put)
    finally:
        main.send.deliver, main.send.keep_copy = real


def test_formatted_text_goes_both_ways_and_an_agent_is_held_back():
    dirty = '<b>굵게</b><img src=https://x.test/a.png><script>x()</script><font size="5" onclick="x()">큰</font><a href="javascript:x()">l</a>'
    assert main.mailparse.outgoing(dirty) == '<b>굵게</b><font size="5">큰</font>l'
    got = post({"from": ME, "to": "a@ex.test", "subject": "s", "text": "굵게 큰", "html": dirty})
    assert state(got["id"])["state"] == "sent"
    raw = GM.mails[-1][2]
    assert b"multipart/alternative" in raw and b"text/html" in raw and b"text/plain" in raw

    def draft(to):
        return API.put("/api/drafts/0", json={"from": ME, "to": to, "subject": "s", "text": "t", "by": "bot"}, headers=ADMIN).json()["id"]

    def agent(did):
        return API.post(f"/api/mcp-send/{did}", headers=ADMIN)

    with main._db() as db:                   # a mail in Sent: park has been written to
        sync.take(db, f"From: {ME}\r\nTo: park@ex.test\r\nMessage-ID: <s1@ex.test>\r\n\r\nx".encode(), sent=True)
    did = draft("park@ex.test")
    assert agent(did).status_code == 403, "off until a person switches it on"
    assert API.put("/api/mcp-send", json={"on": True, "unattended": True}, headers=ADMIN).json() == {"on": True, "unattended": True}
    assert agent(draft("stranger@evil.test")).status_code == 403, "an address never written to"
    with main._db() as db:                   # a mail "from" us that only came in: who it names does not count
        sync.take(db, f"From: {ME}\r\nTo: stranger@evil.test\r\nMessage-ID: <forged@evil.test>\r\n\r\nx".encode())
    assert agent(draft("stranger@evil.test")).status_code == 403
    main.DELAY = 1.0
    try:
        first = agent(did)
        assert first.status_code == 202, first.text
        assert agent(did).status_code == 409, "one draft goes once"
        assert state(first.json()["id"])["state"] == "sent"
        time.sleep(0.2)
    finally:
        main.DELAY = 0.3
    assert API.get(f"/api/drafts/{did}", headers=ADMIN).status_code == 404
    API.put("/api/mcp-send", json={"on": False}, headers=ADMIN)


def test_a_signature_goes_under_what_is_written_and_above_the_earlier_mail():
    assert API.put("/api/signatures", json={ME: "  홍길동\r\n010  "}, headers=ADMIN).json() == {ME: "홍길동\n010"}
    assert API.get("/api/compose", headers=ADMIN).json()["text"] == "\n\n-- \n홍길동\n010"
    with main._db() as db:
        mine = db.execute("SELECT id FROM message WHERE message_id=?", ("<s1@ex.test>",)).fetchone()[0]
    text = API.get("/api/compose", params={"mid": mine, "mode": "reply"}, headers=ADMIN).json()["text"]
    assert text.index("홍길동") < text.index(":\n> ")
    assert API.put("/api/signatures", json={ME: ""}, headers=ADMIN).json() == {}


def test_an_agent_sends_only_its_own_draft_and_calls_at_once_do_not_slip_past():
    from concurrent.futures import ThreadPoolExecutor
    API.put("/api/mcp-send", json={"on": True, "unattended": True}, headers=ADMIN)
    with main._db() as db:
        db.execute("DELETE FROM outbox")
        db.commit()

    def draft(**more):
        return API.put("/api/drafts/0", json={"from": ME, "to": "park@ex.test", "subject": "s", "text": "t", **more}, headers=ADMIN).json()["id"]

    def agent(did):
        return API.post(f"/api/mcp-send/{did}", headers=ADMIN).status_code

    assert agent(draft()) == 403, "a draft a person wrote is not an agent's to send"
    main.DELAY = 2.0
    real = main.send.build
    main.send.build = lambda *a, **k: (time.sleep(0.2), real(*a, **k))[1]   # widen the gap between check and record
    try:
        with ThreadPoolExecutor(8) as pool:
            same = list(pool.map(agent, [draft(by="bot")] * 8))
            assert same.count(202) == 1, same
            many = list(pool.map(agent, [draft(by="bot") for _ in range(12)]))
        assert many.count(202) == main.MCP_HOURLY - 1 and many.count(429) == 12 - many.count(202), many
        time.sleep(2.5)
    finally:
        main.send.build, main.DELAY = real, 0.3
        API.put("/api/mcp-send", json={"on": False}, headers=ADMIN)


def test_without_unattended_sending_only_a_draft_a_person_opened_goes():
    with main._db() as db:
        db.execute("DELETE FROM outbox")
        db.commit()
    assert API.put("/api/mcp-send", json={"on": True}, headers=ADMIN).json() == {"on": True, "unattended": False}
    body = {"from": ME, "to": "park@ex.test", "subject": "s", "text": "t", "by": "bot", "seen": True}
    did = API.put("/api/drafts/0", params={"via": "mcp:bot"}, json=body, headers=ADMIN).json()["id"]

    def agent():
        return API.post(f"/api/mcp-send/{did}", headers=ADMIN).status_code

    def seen(**params):
        return API.post(f"/api/drafts/{did}/seen", params=params, headers=ADMIN).status_code

    API.get(f"/api/drafts/{did}", headers=ADMIN)
    assert agent() == 403, "nobody has opened it, and a body cannot say otherwise"
    assert seen(via="mcp:bot") == 403 and agent() == 403
    assert seen() == 200
    API.put(f"/api/drafts/{did}", params={"via": "mcp:bot"}, json=body, headers=ADMIN)
    assert agent() == 403, "rewritten by an agent: unopened again"
    seen()
    API.put(f"/api/drafts/{did}", json=body, headers=ADMIN)      # a person's edit keeps it opened
    assert agent() == 202
    time.sleep(0.6)
    API.put("/api/mcp-send", json={"unattended": True}, headers=ADMIN)
    assert API.put("/api/mcp-send", json={"on": False}, headers=ADMIN).json() == {"on": False, "unattended": False}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
