"""Stage 2 checks: Korean, threads, search, safe HTML, who may enter. Fake mail only.
Run: python tests/test_view.py (or pytest)."""
import atexit
import base64
import datetime
import json
import os
import shutil
import sys
import tempfile
import threading
import unicodedata
from html.parser import HTMLParser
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

import mailparse                               # noqa: E402
import main                                    # noqa: E402
import sync                                    # noqa: E402
from fake_imap import FakeIMAP                 # noqa: E402

NOW = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
ME, WORK = "me@gmail.test", "me@work.test"
NFD_NAME = unicodedata.normalize("NFD", "한글 보고서.pdf")


def b64(s, cs):
    return f"=?{cs}?B?{base64.b64encode(s.encode(cs)).decode()}?="


EVIL = """<html><head><title>t</title><meta http-equiv="refresh" content="0;url=http://evil.test/refresh">
<link rel="stylesheet" href="http://evil.test/a.css"><base href="http://evil.test/">
<style>@import url(http://evil.test/i.css); p{background:url(http://evil.test/bg.png)}</style>
<script src="http://evil.test/s.js"></script><script>fetch('http://evil.test/x')</script></head>
<body background="http://evil.test/body.png" onload="fetch('http://evil.test/on')">
<p style="color:red" onclick="x()">안녕하세요 <b>본문</b></p>
<img src="http://evil.test/pixel.gif" width="1" height="1"><img src="https://evil.test/p2.png" srcset="https://evil.test/p3.png 2x">
<img src="cid:logo1"><img src=x onerror="fetch('http://evil.test/err')">
<iframe src="http://evil.test/frame"></iframe><object data="http://evil.test/o"></object>
<embed src="http://evil.test/e"><video poster="http://evil.test/v" src="http://evil.test/v2"></video>
<svg onload="fetch('http://evil.test/svg')"><image href="http://evil.test/svgimg"/></svg>
<form action="http://evil.test/form"><input name="a"><button>go</button></form>
<a href="javascript:alert(1)">js</a> <a href="http://phish.test/login">www.mybank.test</a>
<a href="https://ok.test/page">ok.test 바로가기</a> <a href="data:text/html,<script>1</script>">d</a>
<table><tr><td bgcolor="#eee">셀</td></tr></table><!-- <img src="http://evil.test/comment"> -->
</body></html>"""


def raw_mails():
    """uid -> (raw bytes, labels, days ago, seen)"""
    crlf = lambda s: s.replace("\n", "\r\n").encode()
    out = {}
    # 1: EUC-KR subject and body, with a letter only CP949 has (똠)
    out[1] = (crlf(f"From: {b64('김철수', 'euc-kr')} <kim@ex.test>\nTo: {WORK}\nSubject: {b64('회의 안내 똠', 'cp949').replace('cp949', 'euc-kr')}\n"
                   "Message-ID: <a1@ex.test>\nContent-Type: text/plain; charset=euc-kr\nContent-Transfer-Encoding: 8bit\n\n")
              + "내일 회의 자료입니다. 똠방각하\r\n".encode("cp949"), ['"\\\\Inbox"'], 5, False)
    # 2: says us-ascii, is UTF-8; the subject is raw CP949 bytes with no encoding at all
    out[2] = (b"From: lee@ex.test\r\nTo: " + ME.encode() + b"\r\nSubject: " + "출장 보고".encode("cp949")
              + b"\r\nMessage-ID: <a2@ex.test>\r\nContent-Type: text/plain; charset=us-ascii\r\n\r\n"
              + "잘못 표기된 charset 본문 Quarterly".encode(), ['"\\\\Inbox"'], 4, True)
    # 3: a reply to 1 (References), HTML, three attachments with awkward names
    b = "BOUND"
    att = lambda head, data=b"x": (f"--{b}\n{head}\nContent-Transfer-Encoding: base64\n\n"
                                   f"{base64.b64encode(data).decode()}\n")
    out[3] = (crlf(
        f"From: me <{WORK}>\nTo: kim@ex.test\nSubject: Re: {b64('회의 안내', 'utf-8')}\nMessage-ID: <a3@ex.test>\n"
        f"In-Reply-To: <a1@ex.test>\nReferences: <a1@ex.test>\nContent-Type: multipart/mixed; boundary={b}\n\n"
        f"--{b}\nContent-Type: text/html; charset=utf-8\n\n{EVIL}\n"
        + att(f'Content-Type: application/pdf\nContent-Disposition: attachment; filename="{b64(NFD_NAME, "utf-8")}"')
        + att("Content-Type: text/html\nContent-Disposition: attachment; filename*=UTF-8''"
              + "%EA%B2%B0%EA%B3%BC%20%ED%91%9C.html", b"<script>alert(1)</script>")
        + att('Content-Type: application/zip\nContent-Disposition: attachment; filename="../../etc/passwd"')
        + att('Content-Type: image/png\nContent-ID: <logo1>\nContent-Disposition: inline; filename="logo.png"', b"PNG")
        + f"--{b}--\n"), ['"\\\\Sent"'], 3, True)
    # 4: same subject as 1 but not a reply: its own thread
    out[4] = (crlf(f"From: park@ex.test\nTo: {ME}\nSubject: {b64('회의 안내', 'utf-8')}\nMessage-ID: <a4@ex.test>\n\n"
                   "제목만 같은 다른 메일\n"), ['"\\\\Inbox"'], 2, False)
    # 5: in the trash
    out[5] = (crlf(f"From: spam@ex.test\nTo: {ME}\nSubject: trash me\nMessage-ID: <a5@ex.test>\n\n회의 버린 것\n"), [], 1, True)
    return out


def build():
    m = raw_mails()
    mk = lambda u, thr: SimpleNamespace(uid=u, raw=m[u][0], labels=m[u][1], flags={"\\Seen"} if m[u][3] else set(),
                                        date=NOW - datetime.timedelta(days=m[u][2]), msgid=900 + u, thrid=thr)
    folders = {"[Gmail]/All Mail": {"flags": "\\All", "uidvalidity": 1, "msgs": [mk(1, 71), mk(2, 72), mk(3, 71), mk(4, 74)]},
               "[Gmail]/Trash": {"flags": "\\Trash", "uidvalidity": 2, "msgs": [mk(5, 75)]}}
    srv = FakeIMAP(folders)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    acct = {"name": "gmail", "user": ME, "login": srv.user, "password": srv.password, "imap_ssl": False,
            "imap_host": "127.0.0.1", "imap_port": srv.server_address[1]}
    (TMP / "accounts.json").write_text(json.dumps([acct, {"name": "work", "user": WORK, "send_only": True}]))
    db = sync.open_db(TMP / "data" / "mail.db")
    sync.sync_account(db, acct)
    db.close()
    srv.shutdown()


def token(role, name="boss", **more):
    return {"Authorization": "Bearer " + jwt.encode({"username": name, "role": role, **more}, auth.SECRET_KEY,
                                                    algorithm="HS256")}


build()
API = TestClient(main.app)                      # no lifespan: nothing fetches in the background
ADMIN = token("manager", "admin")              # the account named admin; the portal has no admin role


def get(path, **params):
    r = API.get(path, params=params, headers=ADMIN)
    assert r.status_code == 200, (path, r.status_code, r.text)
    return r.json()


def subjects(**params):
    return [t["subject"] for t in get("/api/threads", **params)["threads"]]


def test_korean():
    inbox = {t["subject"]: t for t in get("/api/threads", box="inbox")["threads"]}
    assert set(inbox) == {"회의 안내 똠", "출장 보고", "회의 안내"}, set(inbox)
    assert inbox["출장 보고"]["snippet"].startswith("잘못 표기된 charset 본문")
    one = get("/api/thread", account="gmail", thread="71", box="all")["messages"]
    assert [m["sender"] for m in one] == ["김철수 <kim@ex.test>", f"me <{WORK}>"]
    assert "똠방각하" in get(f"/api/message/{one[0]['id']}")["text"]
    files = get(f"/api/message/{one[1]['id']}")["files"]
    assert [f["name"] for f in files] == ["한글 보고서.pdf", "결과 표.html", "_.._etc_passwd"], files
    assert all(unicodedata.is_normalized("NFC", f["name"]) and "/" not in f["name"] for f in files)


def test_threads():
    box = get("/api/threads", box="all")["threads"]
    by = {t["thread"]: t for t in box}
    assert by["71"]["count"] == 2 and by["71"]["attach"] and by["71"]["unread"] == 1
    assert by["74"]["count"] == 1, "제목만 같으면 묶지 않는다"
    assert [t["thread"] for t in box] == ["74", "71", "72"], "새 메일이 있는 대화가 위"
    assert [t["thread"] for t in get("/api/threads", box="sent")["threads"]] == ["71"]
    assert subjects(box="trash") == ["trash me"] and "trash me" not in subjects(box="all")
    assert set(subjects(box="all", addr=WORK)) == {"Re: 회의 안내"}, "WORK 주소로 오간 대화만"
    # without Gmail's thread id: the chain's first mail names the thread, a missing id gets a key
    d = lambda head: mailparse.derive((head + "\r\n\r\nx").encode(), key="acct/f/7")["thread"]
    assert d("Message-ID: <r@x>\r\nReferences: <root@x> <mid@x>") == "<root@x>"
    assert d("Message-ID: <r@x>\r\nIn-Reply-To: <p@x>") == "<p@x>"
    assert d("Message-ID: <solo@x>") == "<solo@x>" and d("Subject: none") == "acct/f/7"
    page = get("/api/threads", box="all", limit=2)
    assert len(page["threads"]) == 2 and page["more"]
    assert [t["thread"] for t in get("/api/threads", box="all", limit=2, before=page["more"])["threads"]] == ["72"]


def test_addresses_offered_while_typing():
    got = get("/api/addresses", q="ex.test")["addresses"]
    assert got and all("@ex.test" in a for a in got) and len(got) <= 8
    assert get("/api/addresses", q="gmail.test")["addresses"] == [], "내 주소는 권하지 않는다"
    assert get("/api/addresses", q="")["addresses"] == [] and get("/api/addresses", q='%_"')["addresses"] == []
    assert API.get("/api/addresses", params={"q": "ex"}).status_code in (401, 403)


def test_search():
    assert set(subjects(box="all", q="회의")) == {"회의 안내", "Re: 회의 안내"}, "두 글자도 찾는다"
    assert subjects(box="all", q="똠방각하") == ["회의 안내 똠"]            # the mail that matched, not its thread's newest
    assert subjects(box="all", q="quarterly") == ["출장 보고"], "대소문자 구분 없이"
    assert subjects(box="all", q="김철수") and subjects(box="all", q="안녕하세요") == ["Re: 회의 안내"]
    assert subjects(box="all", q=unicodedata.normalize("NFD", "출장")) == ["출장 보고"]
    assert subjects(box="all", q="회의 버린") == [] and subjects(box="trash", q="회의 버린") == ["trash me"]
    assert subjects(box="all", q='100% "_') == []                        # odd input is words, not syntax


class Loads(HTMLParser):
    """Everything in a page that could make a browser ask the network for something by itself."""
    def __init__(self):
        super().__init__()
        self.found, self.tags, self.meta = [], set(), []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        a = dict(attrs)
        if tag == "meta":
            self.meta.append(a)
        for k, v in a.items():
            if k.startswith("on") or k in ("srcset", "background", "poster", "action", "data", "ping", "formaction"):
                self.found.append((tag, k, v))
            elif k in ("src", "href") and not (tag == "a" and k == "href") and not (v or "").startswith("data:image/"):
                self.found.append((tag, k, v))


def test_html_asks_for_nothing():
    reply = get("/api/thread", account="gmail", thread="71", box="all")["messages"][1]["id"]
    got = get(f"/api/message/{reply}")
    page = got["html"]
    seen = Loads()
    seen.feed(page)
    assert seen.found == [], seen.found
    assert not seen.tags & {"script", "link", "iframe", "object", "embed", "form", "input", "svg", "video", "image"}
    assert [m.get("http-equiv") for m in seen.meta] == [None, "Content-Security-Policy"], "메일의 meta는 남지 않는다"
    csp = seen.meta[1]["content"]
    assert "default-src 'none'" in csp and "img-src data:" in csp and "http" not in csp
    assert "evil.test/comment" not in page and "alert(1)" not in page and "fetch(" not in page
    assert "<img>" not in page and "<img " in page
    assert got["blocked"] == 1 and "안녕하세요" in page and 'src="data:image/png;base64,UE5H"' in page
    assert "[실제 주소: phish.test]" in page and page.count("실제 주소") == 1, "글자와 다른 곳으로 가는 링크를 밝힌다"
    assert 'href="https://ok.test/page"' in page and 'rel="noopener noreferrer"' in page
    assert "javascript:" not in page and "data:text/html" not in page
    assert [f["name"] for f in got["files"]] == ["한글 보고서.pdf", "결과 표.html", "_.._etc_passwd"], "본문 그림은 첨부 목록에 없다"
    shown = get(f"/api/message/{reply}", images=1)                       # the reader pressed "show images"
    assert "https://evil.test/p2.png" in shown["html"] and "http://evil.test/pixel.gif" not in shown["html"]
    # a mail whose only pictures are trackers offers nothing to show, and never loads them
    only = mailparse.clean_html('<p>hi</p><img src="https://t.test/o.gif" width=1 height=1>'
                                '<img src="https://t.test/h.gif" style="display:none">', True)
    assert only[2] == 0 and "t.test" not in only[0]
    assert shown["blocked"] == 0 and "img-src data: https:" in shown["html"]


def test_outlook_and_original_message_fold_to_the_end():
    o = mailparse.clean_html('<div><div>네</div><div><div id="appendonsend"></div><hr><div id="divRplyFwdMsg">From: a</div></div>'
                             '<div>옛 본문</div></div>')[0]
    assert o.count("<details") == 1 and o.index("네") < o.index("<details") < o.index("From: a")
    assert o.index("옛 본문") < o.index("</details>"), "표시가 감싼 칸 안에 있어도 끝까지 접힌다"
    m = mailparse.clean_html('<div><p>네</p><div><p>-----Original Message-----</p></div><p>옛</p></div>')[0]
    assert m.index("<details") < m.index("Original Message") and m.index("옛") < m.index("</details>")
    assert "<details" not in mailparse.clean_html('<p>-----Original Message-----</p><p>forwarded only</p>')[0]
    assert mailparse.fold_text("ok\n-----Original Message-----\nFrom: a\nold") == [[False, "ok"], [True, "-----Original Message-----\nFrom: a\nold"]]


def test_list_says_what_a_mail_is():
    rows = {t["thread"]: t for t in get("/api/threads", box="inbox")["threads"]}
    talk, lone = rows["71"], rows["74"]
    assert talk["count"] == 2 and talk["files"] == 3, "받은편지함에 한 통뿐이어도 내 답장과 그 첨부까지 센다"
    assert (lone["count"], lone["files"]) == (1, 0), lone      # `solo` needs an account that sends: seen in tests/demo.py
    assert mailparse.derive(raw_mails()[3][0])["has_attach"] == 3, "본문 그림은 세지 않는다"


def test_quotes_fold():
    # the sure marks fold, once, around the whole quote; the mail cannot bring a <details> of its own
    g = mailparse.clean_html('<div>네</div><div class="gmail_quote"><div>On x wrote:</div>'
                             '<blockquote class="gmail_quote">옛 <div class="gmail_quote">더 옛</div></blockquote></div><p>끝</p>')[0]
    assert g.count("<details") == 1 and g.index("네") < g.index("<details") < g.index("On x wrote")
    assert g.index("더 옛") < g.index("</details>") < g.index("끝")
    a = mailparse.clean_html('<p>ok</p><blockquote type="cite">old</blockquote>')[0]
    assert '<details class="lk-q">' in a and a.index("old") < a.index("</details>")
    plain = mailparse.clean_html('<p>ok</p><blockquote>a quote of someone</blockquote><details><summary>x</summary>y</details>')[0]
    assert "<details" not in plain and "<summary" not in plain
    assert "<details" not in mailparse.clean_html('<div class="gmail_quote">forwarded only</div>')[0], "인용뿐인 메일은 펴 둔다"
    parts = mailparse.fold_text("네 알겠습니다.\n\nOn Mon, a@b.test wrote:\n> 첫 줄\n>\n\n> 둘째\n\n감사합니다")
    assert parts == [[False, "네 알겠습니다.\n"], [True, "On Mon, a@b.test wrote:\n> 첫 줄\n>\n\n> 둘째"], [False, "\n감사합니다"]], parts
    assert mailparse.fold_text("> only\n> quote") == [[False, "> only\n> quote"]]
    assert mailparse.fold_text("no quote: here") == [[False, "no quote: here"]]


def test_attachment_is_only_a_download():
    reply = get("/api/thread", account="gmail", thread="71", box="all")["messages"][1]["id"]
    n = next(f["n"] for f in get(f"/api/message/{reply}")["files"] if f["name"].endswith(".html"))
    r = API.get(f"/api/message/{reply}/file/{n}", headers=ADMIN)
    assert r.content == b"<script>alert(1)</script>"
    assert r.headers["content-type"] == "application/octet-stream" and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"].startswith("attachment;")
    assert API.get(f"/api/message/{reply}/file/99", headers=ADMIN).status_code == 404


def test_who_may_enter():
    code = lambda h, path="/api/threads": API.get(path, headers=h).status_code
    assert code({}) == 401 and code(token("user")) == 403 and code(token("manager", "kim")) == 403
    assert code(token("manager", "admin", via="note")) == 403, "다른 서비스가 대신 받은 토큰은 안 된다"
    assert code(token("user", "admin")) == 403 and code(token("admin", "boss")) == 403 and code(token("manager", "claude")) == 403
    for path in ("/api/me", "/api/thread?account=gmail&thread=71", "/api/message/1", "/api/message/1/file/0"):
        assert code(token("manager", "kim"), path) == 403, path
    put = lambda h, name: API.put("/api/manager", json={"manager": name}, headers=h).status_code
    assert put(token("manager", "kim"), "kim") == 403 and put(ADMIN, "kim,lee") == 400 and put(ADMIN, "kim") == 200
    assert code(token("manager", "kim")) == 200 and code(token("manager", "lee")) == 403
    assert code(token("user", "kim")) == 403, "이름이 같아도 매니저가 아니면 안 된다"
    assert code(token("manager", "kim"), "/api/accounts") == 200, "적힌 매니저는 admin과 같다"
    assert put(token("manager", "lee"), "lee") == 403 and put(token("manager", "kim"), "") == 200
    assert code(token("manager", "kim")) == 403 and code(token("manager", "kim"), "/api/accounts") == 403
    log = (TMP / "data" / "audit.log").read_text()
    assert log.count("\n") == 2 and "'' -> 'kim'" in log and "kim\tmanager: 'kim' -> ''" in log
    assert oct(os.stat(TMP / "data" / "access.json").st_mode & 0o777) == "0o600"
    assert get("/api/me")["addresses"] == [ME, WORK]


def test_old_file_is_brought_up_to_date():
    """A DB written by stage 1 (no derived columns, no index) opens and is searchable after reindex."""
    p = TMP / "old.db"
    import sqlite3
    old = sqlite3.connect(p)
    old.executescript("CREATE TABLE message(id INTEGER PRIMARY KEY, account TEXT NOT NULL, folder TEXT NOT NULL, uid INTEGER NOT NULL,"
                      " gm_msgid TEXT, gm_thrid TEXT, labels TEXT, flags TEXT, internaldate TEXT, size INTEGER, message_id TEXT,"
                      " in_reply_to TEXT, refs TEXT, subject TEXT, sender TEXT, recipients TEXT, cc TEXT, date TEXT,"
                      " raw BLOB NOT NULL, UNIQUE(account, folder, uid));")
    old.execute("INSERT INTO message(account, folder, uid, raw) VALUES('a', 'f', 1, ?)", (raw_mails()[1][0],))
    old.commit()
    old.close()
    db = sync.open_db(p)
    assert sync.reindex(db) == 1 and sync.reindex(db) == 0
    assert db.execute("SELECT subject, thread FROM message").fetchone() == ("회의 안내 똠", "<a1@ex.test>")
    assert db.execute("SELECT count(*) FROM fts WHERE fts MATCH '\"똠방각하\"'").fetchone()[0] == 1
    db.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
