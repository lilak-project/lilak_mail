"""mail backend — reading the host's copy of the mail, and sending (stage 3).

Who may enter: the portal account named `admin` (MAIL_OWNER), and the one other manager
account it names in the settings (none at first). Everyone else, managers included, gets
403. (The portal has two roles, user and manager; "admin" is an account, not a role.)
The mail DB lives outside the portal's data folder (MAIL_DATA_DIR), so portal sync and
backups never carry it; each host fetches its own copy from the mail server.
Reading never writes to the mail server. Sending hands a mail to the address's own SMTP
server once, ten seconds after it was asked for (so it can be called back), and files a copy
in Sent. Logs carry counts and error names only.
"""
import base64
import datetime
import hashlib
import json
import os
import re
import secrets
import threading
import time
import unicodedata
from contextlib import asynccontextmanager, closing
from pathlib import Path
from email.utils import getaddresses
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, HTTPException
from fastapi.responses import Response
from lilak_portal_auth import reach_info, reach_text, signed_in

import mailparse
import send
import sync

DATA = Path(os.environ.get("MAIL_DATA_DIR") or "~/mail_app/data").expanduser()
ACCOUNTS = Path(os.environ.get("MAIL_ACCOUNTS") or DATA.parent / "accounts.json").expanduser()
# What is ours alone and worth having on every host — drafts, favourites — is kept as one small
# file each in the portal's project folder, which portal sync carries (and merges) between hosts.
# The mail itself is not: each host fetches its own copy, and the mail server is what they agree on.
# Never in here: passwords, the outbox (a second host would send it again), who may enter.
# A host that keeps the mail folder encrypted (and opens it by hand after a reboot) names a file
# that exists only inside the opened folder. While it is missing nothing here is read or made:
# an empty folder must not get a new, empty mail DB that the opened one would later hide.
MARK = os.environ.get("MAIL_UNLOCK_MARK")
LOCKED_SAYS = "메일 폴더가 잠겨 있습니다. 서버에서 폴더를 연 뒤 다시 시도합니다."


def locked():
    return bool(MARK) and not Path(MARK).expanduser().is_file()


SHARED = Path(os.environ.get("PORTAL_PROJECT_DATA") or DATA / "shared").expanduser()
DIST = Path(os.environ.get("MAIL_DIST_DIR", "./dist"))
OWNER = os.environ.get("MAIL_OWNER") or "admin"
EVERY = 120                                   # seconds between fetches
DELAY = 10                                    # seconds a mail waits before it goes: time to call it back
# ponytail: a fetch every two minutes; hold an IDLE connection when two minutes is too slow.
BOXES = {"inbox": ("all", "\\Inbox"), "sent": ("all", "\\Sent"), "all": ("all", None),
         "trash": ("trash", None), "junk": ("junk", None)}
STATUS = {"at": None, "error": None, "stored": 0}
WAKE = threading.Event()


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _accounts():
    try:
        return json.loads(ACCOUNTS.read_text())
    except (OSError, ValueError):
        return []


def _db():
    if locked():
        raise HTTPException(503, LOCKED_SAYS)
    return closing(sync.open_db(DATA / "mail.db"))


def _access():
    try:
        return json.loads((DATA / "access.json").read_text())
    except (OSError, ValueError):
        return {}


def _audit(who, what):
    if locked():
        return
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(os.open(DATA / "audit.log", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as f:
        f.write(f"{_now()}\t{who}\t{what}\n")


def _is(me, name):
    # a token another service asked for on someone's behalf (via) is not that person at the screen
    return bool(name) and not me.get("via") and (me.get("role") or "").lower() == "manager" \
        and (me.get("username") or "") == name


def admin(me: dict = Depends(signed_in)) -> dict:
    if locked():
        raise HTTPException(503, LOCKED_SAYS)
    if not _is(me, OWNER):
        raise HTTPException(403, f"{OWNER} 계정만 할 수 있습니다.")
    return me


def allowed(me: dict = Depends(signed_in)) -> dict:
    if locked():
        raise HTTPException(503, LOCKED_SAYS)
    if not (_is(me, OWNER) or _is(me, _access().get("manager"))):
        raise HTTPException(403, "이 서비스는 정해진 계정만 들어갈 수 있습니다.")
    got = reach_info(DATA, "메일 사본을 두는 폴더")
    if got["status"] != "approved":
        raise HTTPException(503, f"메일 폴더({DATA}): {reach_text(got['status'])}")
    return me


def _loop(ready=False):
    while True:
        try:
            if locked():
                ready = False
                STATUS.update(at=_now(), error="Locked")
            elif not ready:                   # at the start, and each time the folder is opened again
                move_out()
                resume()
                ready = True
            if ready and reach_info(DATA, "메일 사본을 두는 폴더")["status"] == "approved":
                stored = 0
                with _db() as db:
                    sync.reindex(db)
                    for acct in _accounts():
                        if not acct.get("send_only") and acct.get("imap_host"):
                            stored += sum(sync.sync_account(db, acct).values())
                STATUS.update(at=_now(), error=None, stored=stored)
        except Exception as e:                # the name only: a message could quote the server
            STATUS.update(at=_now(), error=type(e).__name__)
        WAKE.wait(EVERY)
        WAKE.clear()


@asynccontextmanager
async def lifespan(_app):
    ready = not locked()
    if ready:                                 # first, alone: two openers making the file at once collide
        move_out()
        resume()
    if MARK or _accounts():                   # a host with no accounts set up fetches nothing
        threading.Thread(target=_loop, args=(ready,), daemon=True).start()
    yield


app = FastAPI(title="mail", lifespan=lifespan)


@app.get("/api/me")
def me_(me: dict = Depends(allowed)) -> dict:
    with _db() as db:
        counts = dict(db.execute("SELECT f.role, count(m.id) FROM folder f LEFT JOIN message m "
                                 "ON m.account=f.account AND m.folder=f.name GROUP BY f.role"))
    return {"addresses": [a["user"].lower() for a in _accounts() if "@" in a.get("user", "")],
            "admin": _is(me, OWNER), "manager": _access().get("manager") or "",
            "status": STATUS, "counts": counts}


@app.post("/api/sync")
def sync_now(_: dict = Depends(allowed)) -> dict:
    WAKE.set()
    return {"ok": True}


@app.put("/api/manager")
def set_manager(body: dict = Body(...), me: dict = Depends(admin)) -> dict:
    """The one manager account that may enter besides admin ('' for none). Kept on this host only."""
    name = str(body.get("manager") or "").strip()
    if len(name) > 80 or any(c.isspace() or c == "," for c in name):
        raise HTTPException(400, "계정 이름 하나만 적습니다.")
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    was = _access().get("manager") or ""
    with open(os.open(DATA / "access.json", os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o600), "w") as f:
        json.dump({"manager": name}, f)
    _audit(me.get("username") or "", f"manager: '{was}' -> '{name}'")
    return {"manager": name}


def _like(term):
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _where(box, addr, q):
    if box not in BOXES:
        raise HTTPException(400, "그런 편지함이 없습니다.")
    role, label = BOXES[box]
    w, p = ["m.folder IN (SELECT name FROM folder f WHERE f.role=? AND f.account=m.account)"], [role]
    if label:
        w.append("EXISTS (SELECT 1 FROM json_each(m.labels) WHERE value=?)")
        p.append(label)
    if addr:                                  # the mail came to this address, or went out from it
        w.append("(instr(' '||m.rcpt||' ', ' '||?||' ') OR m.from_addr=?)")
        p += [addr.lower(), addr.lower()]
    terms = unicodedata.normalize("NFC", q or "").split()
    long = [t for t in terms if len(t) >= 3]
    if long:                                  # the trigram index finds three letters and up
        w.append("m.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
        p.append(" AND ".join('"' + t.replace('"', '""') + '"' for t in long))
    for t in terms:
        if len(t) < 3:                        # shorter words ("회의") are scanned for
            w.append("(" + " OR ".join(f"m.{c} LIKE ? ESCAPE '\\'" for c in
                                       ("subject", "sender", "recipients", "body_text")) + ")")
            p += [_like(t)] * 4
    return " AND ".join(w), p


@app.get("/api/threads")
def threads(box: str = "inbox", addr: str = "", q: str = "", before: str = "", limit: int = 50,
            _: dict = Depends(allowed)) -> dict:
    where, p = _where(box, addr, q)
    limit = max(1, min(limit, 200))
    # the columns beside max() are those of the newest mail of each thread (SQLite's rule)
    sql = (f"SELECT m.account, m.thread, count(*), max(m.internaldate), m.subject, m.sender, m.recipients, "
           f"substr(m.body_text, 1, 160), sum(m.flags NOT LIKE '%\\Seen%'), sum(m.has_attach), m.cc, m.labels, "
           f"sum(m.flags LIKE '%\\Flagged%') "
           f"FROM message m WHERE {where} GROUP BY m.account, m.thread "
           f"HAVING max(m.internaldate) < ? ORDER BY max(m.internaldate) DESC LIMIT ?")
    with _db() as db:
        rows = db.execute(sql, (*p, before or "9", limit + 1)).fetchall()
    mine, favs = set(_senders()), _favs()
    has = lambda line: any(a.lower() in mine for _n, a in getaddresses([line or ""]))   # noqa: E731
    out = [{"account": r[0], "thread": r[1], "count": r[2], "date": r[3], "subject": r[4], "sender": r[5],
            "recipients": r[6], "snippet": " ".join((r[7] or "").split()), "unread": r[8], "attach": bool(r[9]),
            # how the newest mail reached me: named in To, in Cc, or neither (a list, a hidden copy, a forward)
            "star": bool(r[12]), "fav": (r[0], r[1]) in favs,
            "kind": "to" if has(r[6]) else "cc" if has(r[10]) else "",
            "tags": [x for x in json.loads(r[11] or "[]") if not x.startswith("\\")]}       # Gmail's own (\Inbox, \Sent) left out
           for r in rows[:limit]]
    # ponytail: the cursor is the last date shown; threads sharing that very second are skipped.
    return {"threads": out, "more": out[-1]["date"] if len(rows) > limit else ""}


@app.get("/api/thread")
def thread(account: str, thread: str, box: str = "inbox", _: dict = Depends(allowed)) -> dict:
    role = BOXES.get(box, BOXES["inbox"])[0]
    with _db() as db:
        rows = db.execute(
            "SELECT m.id, m.subject, m.sender, m.recipients, m.cc, m.internaldate, m.flags, m.has_attach, m.rcpt, "
            "m.from_addr, m.labels FROM message m WHERE m.account=? AND m.thread=? AND m.folder IN "
            "(SELECT name FROM folder f WHERE f.role=? AND f.account=m.account) ORDER BY m.internaldate",
            (account, thread, role)).fetchall()
    return {"messages": [{"id": r[0], "subject": r[1], "sender": r[2], "recipients": r[3], "cc": r[4], "date": r[5],
                          "unread": "\\Seen" not in (r[6] or ""), "attach": bool(r[7]), "rcpt": (r[8] or "").split(),
                          "from": r[9], "labels": json.loads(r[10] or "[]")} for r in rows]}


def _raw(mid):
    with _db() as db:
        row = db.execute("SELECT raw FROM message WHERE id=?", (mid,)).fetchone()
    if row is None:
        raise HTTPException(404, "그 메일이 없습니다.")
    return mailparse.contents(mailparse.parse(row[0]))


@app.get("/api/message/{mid}")
def message(mid: int, images: int = 0, _: dict = Depends(allowed)) -> dict:
    """One mail's body. `html` is a whole page for a sandboxed frame (see mailparse.clean_html)."""
    text, htm, files = _raw(mid)
    page, blocked = (None, 0)
    if htm is not None:
        page, _text, blocked = mailparse.clean_html(htm, bool(images), files)
    return {"text": None if page else (text or ""), "html": page, "blocked": blocked,
            "files": [{k: f[k] for k in ("n", "name", "type", "size")} for f in files
                      if not (f["cid"] and f["type"].startswith("image/") and page)]}


@app.get("/api/message/{mid}/text")
def message_text(mid: int, _: dict = Depends(allowed)) -> dict:
    """One mail as plain words (an HTML mail read down to its text) and its files' names: for an agent."""
    text, htm, files = _raw(mid)
    if htm is not None and not (text or "").strip():
        text = mailparse.clean_html(htm, False, files)[1]
    return {"text": text or "", "files": [f["name"] for f in files if not f["cid"]]}


@app.middleware("http")
async def _via(request, call_next):
    """A call that says it comes from an agent (?via=mcp:NAME, set by the portal's MCP server) is written
    down: who, which route, how it went. The query (search words) is not."""
    resp = await call_next(request)
    via = request.query_params.get("via")
    if via and request.url.path.startswith("/api/"):
        _audit(re.sub(r"[^\w.:-]", "", via)[:40], f"{request.method} {request.url.path} {resp.status_code}")
    return resp


@app.get("/api/message/{mid}/file/{n}")
def attachment(mid: int, n: int, _: dict = Depends(allowed)) -> Response:
    f = next((f for f in _raw(mid)[2] if f["n"] == n), None)
    if f is None:
        raise HTTPException(404, "그 첨부파일이 없습니다.")
    # always a download of plain bytes: a mail's HTML or SVG must never open as a page of this site
    return Response(f["data"], media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f['name'])}",
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'"})


# ── sending ──────────────────────────────────────────────────────────────────

def _senders():
    """{address: account} for the accounts that can send."""
    return {a["user"].lower(): a for a in _accounts() if a.get("smtp_host") and "@" in a.get("user", "")}


def _my_name(acct):
    """The name mail from this address goes out under: accounts.json `from_name`.
    Not guessed from past mail: a NAS that sends its notices through the same address
    outnumbered the person, and a test mail went out under the NAS's name (2026-12-22)."""
    return re.sub(r"[\r\n\x00]+", " ", str(acct.get("from_name") or "")).strip()


def _line(pairs):
    return ", ".join(f"{n} <{a}>" if n else a for n, a in pairs)


@app.get("/api/compose")
def compose(mid: int = 0, mode: str = "new", _: dict = Depends(allowed)) -> dict:
    """What a new mail starts with: answering (reply, all) or passing on (forward) mail `mid`."""
    mine = list(_senders())
    out = {"from": mine[0] if mine else "", "to": "", "cc": "", "subject": "", "text": "", "reply_to": 0,
           "forward_of": 0, "files": []}
    if not mid or mode not in ("reply", "all", "forward"):
        return out
    with _db() as db:
        row = db.execute("SELECT raw, from_addr, rcpt FROM message WHERE id=?", (mid,)).fetchone()
    if row is None:
        raise HTTPException(404, "그 메일이 없습니다.")
    msg = mailparse.parse(row[0])
    text, htm, files = mailparse.contents(msg)
    if text is None and htm is not None:
        text = mailparse.clean_html(htm)[1]
    head = lambda n: mailparse.header(msg, n)   # noqa: E731
    pairs = lambda *names: [(mailparse.nfc(n), a) for n, a in getaddresses([head(h) for h in names]) if "@" in a]   # noqa: E731
    sent_by_me = row[1] in mine
    # answer from the address the mail came to (the work one, forwarded into Gmail, stays the work one)
    # ...looked for where it was written to first: To, then Cc, then the forwarding headers.
    came = [a.lower() for _, a in pairs("To")] + [a.lower() for _, a in pairs("Cc")] + (row[2] or "").split()
    out["from"] = row[1] if sent_by_me else next((a for a in came if a in mine), out["from"])
    subject = head("Subject")
    if mode == "forward":
        out.update(forward_of=mid, subject=subject if subject.lower().startswith(("fwd:", "fw:")) else f"Fwd: {subject}",
                   files=[{k: f[k] for k in ("n", "name", "size")} for f in files
                          if not (f["cid"] and f["type"].startswith("image/"))],
                   text="\n\n---------- 전달된 메일 ----------\n" + "".join(
                       f"{label}: {head(h)}\n" for label, h in (("보낸이", "From"), ("날짜", "Date"), ("제목", "Subject"), ("받는이", "To"), ("참조", "Cc")) if head(h))
                   + "\n" + (text or ""))
        return out
    to = pairs("To") if sent_by_me else (pairs("Reply-To") or pairs("From"))
    cc = []
    if mode == "all":
        seen = {a.lower() for _, a in to} | set(mine)
        for n, a in (pairs("Cc") if sent_by_me else pairs("To", "Cc")):
            if a.lower() not in seen:
                seen.add(a.lower())
                cc.append((n, a))
    body = re.sub(r"\n\s*\n(\s*\n)+", "\n\n", (text or "").strip())      # a mail made from HTML is full of empty lines
    quoted = "\n".join("> " + line for line in body.splitlines())
    out.update(reply_to=mid, to=_line(to), cc=_line(cc),
               subject=subject if subject.lower().startswith("re:") else f"Re: {subject}",
               text="\n\n" + ", ".join(x for x in (head("Date"), head("From")) if x) + f":\n{quoted}\n")
    return out


def _go(oid):
    """Hand one waiting mail over, once. Called by its timer."""
    with _db() as db:
        took = db.execute("UPDATE outbox SET state='sending' WHERE id=? AND state='queued'", (oid,)).rowcount
        db.commit()
        if not took:                            # called back meanwhile, or already taken
            return
        name, rcpt, raw, kept = db.execute("SELECT account, rcpt, raw, kept FROM outbox WHERE id=?", (oid,)).fetchone()
    accts = _accounts()
    acct = next((a for a in accts if a.get("name") == name), None)
    state, err = "sent", None
    try:
        if acct is None:
            raise send.Refused("NoAccount")
        send.deliver(acct, raw, json.loads(rcpt))
        if acct.get("send_only"):               # its server keeps no Sent folder for us
            try:
                send.keep_copy(next(a for a in accts if a.get("imap_host")), kept)
            except Exception as e:
                err = f"copy:{type(e).__name__}"
    except send.Refused as e:
        state, err = "failed", str(e)
    except send.Unknown as e:
        state, err = "unknown", str(e)
    with _db() as db:                           # a sent mail's bytes live in Sent now; a failed one is kept
        db.execute("UPDATE outbox SET state=?, error=?, raw=CASE WHEN ?='sent' THEN x'' ELSE raw END, "
                   "kept=CASE WHEN ?='sent' THEN x'' ELSE kept END WHERE id=?", (state, err, state, state, oid))
        db.commit()
    _audit("-", f"send #{oid} {state} {err or ''}".rstrip())
    WAKE.set()                                  # fetch, so the copy in Sent shows up


def _later(oid, wait):
    t = threading.Timer(max(0.0, wait), _go, (oid,))
    t.daemon = True
    t.start()


def resume():
    """After a restart: what was waiting still goes; what was mid-send is not sent twice."""
    with _db() as db:
        db.execute("UPDATE outbox SET state='unknown', error='Restarted' WHERE state='sending'")
        db.commit()
        waiting = db.execute("SELECT id, send_at FROM outbox WHERE state='queued'").fetchall()
    for oid, at in waiting:
        _later(oid, at - time.time())


@app.post("/api/send", status_code=202)
def send_mail(body: dict = Body(...), me: dict = Depends(allowed)) -> dict:
    """Queue one mail. It goes DELAY seconds later unless called back (DELETE /api/outbox/{id})."""
    acct = _senders().get(str(body.get("from") or "").lower())
    if acct is None:
        raise HTTPException(400, "보내는 주소가 이 서비스의 주소가 아닙니다.")
    try:
        to, cc, bcc = (send.addrs(str(body.get(k) or "")) for k in ("to", "cc", "bcc"))
        files = [{"name": str(f.get("name") or ""), "type": str(f.get("type") or ""),
                  "data": base64.b64decode(str(f.get("data") or ""), validate=True)} for f in body.get("files") or []]
        reply = None
        with _db() as db:
            name = _my_name(acct)
            for key in ("reply_to", "forward_of"):
                if body.get(key):
                    row = db.execute("SELECT raw FROM message WHERE id=?", (int(body[key]),)).fetchone()
                    if row is None:
                        raise ValueError("답하거나 전달하려는 메일이 없습니다.")
                    old = mailparse.parse(row[0])
                    if key == "reply_to":
                        reply = old
                    else:                       # the forwarded mail's own files, those ticked
                        want = {int(n) for n in body.get("forward_files") or []}
                        files += [f for f in mailparse.contents(old)[2] if f["n"] in want]
        raw, rcpt, kept = send.build((name, acct["user"]), to, cc, bcc, str(body.get("subject") or ""),
                                     str(body.get("text") or ""), files, reply)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e) or "보낼 수 없는 내용입니다.") from None
    with _db() as db:
        oid = db.execute("INSERT INTO outbox(created, send_at, state, account, rcpt, raw, kept, who) VALUES (?,?,?,?,?,?,?,?)",
                         (_now(), time.time() + DELAY, "queued", acct["name"], json.dumps(rcpt), raw, kept,
                          me.get("username"))).lastrowid
        db.commit()
    _audit(me.get("username"), f"send #{oid} queued via {acct['name']} to {len(rcpt)} ({len(raw)} bytes)")
    _later(oid, DELAY)
    return {"id": oid, "wait": DELAY, "rcpt": len(rcpt)}


@app.get("/api/outbox/{oid}")
def outbox(oid: int, _: dict = Depends(allowed)) -> dict:
    with _db() as db:
        row = db.execute("SELECT state, error, send_at FROM outbox WHERE id=?", (oid,)).fetchone()
    if row is None:
        raise HTTPException(404, "그 보내기가 없습니다.")
    return {"state": row[0], "error": row[1], "left": max(0, round(row[2] - time.time()))}


@app.delete("/api/outbox/{oid}")
def call_back(oid: int, me: dict = Depends(allowed)) -> dict:
    """Stop a mail that has not gone yet. False once it is on its way."""
    with _db() as db:
        done = db.execute("UPDATE outbox SET state='cancelled', raw=x'', kept=x'' WHERE id=? AND state='queued'", (oid,)).rowcount
        db.commit()
    if done:
        _audit(me.get("username"), f"send #{oid} cancelled")
    return {"cancelled": bool(done)}


# ── favourites: kept here only ───────────────────────────────────────────────

def _put(path, obj):
    """Write one shared record whole: beside it first, then in its place."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _records(kind):
    """Every record of a kind. One that does not read (half-merged by a sync) is passed over."""
    out = []
    for f in sorted((SHARED / kind).glob("*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except (OSError, ValueError):
            pass
    return out


def _fav_file(account, thread):
    return SHARED / "favs" / (hashlib.sha1(f"{account}\0{thread}".encode()).hexdigest()[:16] + ".json")


def _favs():
    # ponytail: read from disk for every list; keep them in memory with the folder's mtime if they grow past hundreds
    return {(str(d.get("account")), str(d.get("thread"))) for d in _records("favs") if isinstance(d, dict)}


@app.post("/api/fav")
def fav(body: dict = Body(...), me: dict = Depends(allowed)) -> dict:
    """Mark a conversation as a favourite, or take the mark off. Nothing goes to the mail server."""
    at = (str(body.get("account") or ""), str(body.get("thread") or ""))
    if not all(at) or max(map(len, at)) > 200:
        raise HTTPException(400, "어느 대화인지 없습니다.")
    if body.get("on"):
        _put(_fav_file(*at), {"account": at[0], "thread": at[1]})
    else:
        _fav_file(*at).unlink(missing_ok=True)
    return {"fav": bool(body.get("on"))}


# ── read marks, archive, trash ───────────────────────────────────────────────

@app.post("/api/mark")
def mark(body: dict = Body(...), me: dict = Depends(allowed)) -> dict:
    """Do one thing to mails, on the mail server first and then in our copy:
    read, unread, archive (out of the inbox), inbox (back into it), trash (Gmail keeps it 30 days)."""
    action = body.get("action")
    if action not in sync.ACTS:
        raise HTTPException(400, "그런 동작이 없습니다.")
    try:
        ids = sorted({int(i) for i in body.get("ids") or []})[:500]
    except (TypeError, ValueError):
        raise HTTPException(400, "메일 번호가 아닙니다.") from None
    at = body.get("thread")                     # a whole conversation, named from the list
    if isinstance(at, dict):
        with _db() as db:
            got = [i for (i,) in db.execute(
                "SELECT m.id FROM message m JOIN folder f ON f.account=m.account AND f.name=m.folder AND f.role='all' "
                "WHERE m.account=? AND m.thread=? ORDER BY m.internaldate", (str(at.get("account")), str(at.get("thread"))))]
        ids = sorted(got[-1:] if action in ("star", "unread") else got)   # a star, or unread, goes on the newest mail, as in Gmail
    with _db() as db:
        rows = db.execute(f"SELECT id, account, folder, uid, flags, labels FROM message WHERE id IN ({','.join('?' * len(ids))})",
                          ids).fetchall() if ids else []
    accts = {a.get("name"): a for a in _accounts() if a.get("imap_host")}
    done = 0
    for name in sorted({r[1] for r in rows}):
        mine = [r for r in rows if r[1] == name]
        places = {}
        for r in mine:
            places.setdefault(r[2], []).append(r[3])
        try:
            sync.act(accts[name], places, action)
        except Exception as e:                  # nothing changed here either: the two stay alike
            raise HTTPException(502, f"메일 서버에서 바꾸지 못했습니다 ({type(e).__name__}).") from None
        with _db() as db:
            for mid, _a, folder, _u, flags, labels in mine:
                fl, lb = set((flags or "").split()), json.loads(labels or "[]")
                moved = action == "trash" or (action == "inbox" and folder not in
                                              {n for (n,) in db.execute("SELECT name FROM folder WHERE role='all' AND account=?", (name,))})
                if moved:                       # it left this folder; the next fetch finds it where it went
                    db.execute("DELETE FROM message WHERE id=?", (mid,))
                    continue
                how, what = sync.ACTS[action]
                if how.endswith("FLAGS") and "LABELS" not in how:
                    fl = fl | {what.strip("()")} if how[0] == "+" else fl - {what.strip("()")}
                if action in ("archive", "inbox"):
                    lb = [x for x in lb if x != "\\Inbox"] + (["\\Inbox"] if action == "inbox" else [])
                db.execute("UPDATE message SET flags=?, labels=? WHERE id=?",
                           (" ".join(sorted(fl)), json.dumps(lb, ensure_ascii=False), mid))
            db.commit()
        done += len(mine)
    _audit(me.get("username"), f"mark {action} {done}")
    if action in ("trash", "inbox"):
        WAKE.set()
    return {"done": done}


# ── drafts ───────────────────────────────────────────────────────────────────
# Ours alone (not Gmail's Drafts): one file each in SHARED/drafts, so portal sync carries them.
DRAFT_KEYS = ("from", "to", "cc", "bcc", "subject", "text", "reply_to", "forward_of", "files", "keep", "own", "by")
DRAFT_ID = re.compile(r"[0-9a-z]{1,16}")


def _draft_file(did):
    if not DRAFT_ID.fullmatch(did):
        raise HTTPException(404, "그 임시저장이 없습니다.")
    return SHARED / "drafts" / f"{did}.json"


def _draft_body(body):
    data = {k: body[k] for k in DRAFT_KEYS if k in body}
    if len(json.dumps(data, ensure_ascii=False)) > 34 << 20:
        raise HTTPException(413, "임시저장하기에 너무 큽니다.")
    return data


@app.get("/api/drafts")
def drafts(_: dict = Depends(allowed)) -> dict:
    out = []
    for rec in _records("drafts"):
        d = rec.get("data") or {}
        out.append({"id": rec.get("id"), "date": rec.get("updatedAt") or rec.get("updated") or "", "who": rec.get("who"), "by": d.get("by") or "", "to": d.get("to") or "",
                    "subject": d.get("subject") or "", "snippet": " ".join(str(d.get("text") or "").split())[:160],
                    "attach": bool(d.get("own") or d.get("keep"))})
    return {"drafts": sorted(out, key=lambda x: x["date"], reverse=True)}


@app.get("/api/drafts/{did}")
def draft(did: str, _: dict = Depends(allowed)) -> dict:
    try:
        return json.loads(_draft_file(did).read_text())["data"]
    except (OSError, ValueError, KeyError):
        raise HTTPException(404, "그 임시저장이 없습니다.") from None


@app.put("/api/drafts/{did}")
def save_draft(did: str, body: dict = Body(...), me: dict = Depends(allowed)) -> dict:
    """Save a mail being written. did 0 makes a new one."""
    data = _draft_body(body)
    who = me.get("username")
    if did == "0":
        did = secrets.token_hex(6)          # not a counter: two hosts make drafts without asking each other
    else:
        try:
            who = json.loads(_draft_file(did).read_text()).get("who")
        except (OSError, ValueError):
            raise HTTPException(404, "그 임시저장이 없습니다.") from None
    # updatedAt is what portal sync reads when both hosts changed the same draft: the later one stays
    _put(_draft_file(did), {"id": did, "updatedAt": _now(), "who": who, "data": data})
    return {"id": did}


@app.delete("/api/drafts/{did}")
def drop_draft(did: str, _: dict = Depends(allowed)) -> dict:
    f = _draft_file(did)
    had = f.is_file()
    f.unlink(missing_ok=True)
    return {"deleted": had}


def move_out():
    """Once, for a file from before: drafts and favourites leave the mail DB for SHARED."""
    with _db() as db:
        have = {n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('draft','fav')")}
        if "draft" in have:
            for i, updated, who, data in db.execute("SELECT id, updated, who, data FROM draft"):
                if not _draft_file(str(i)).exists():
                    _put(_draft_file(str(i)), {"id": str(i), "updatedAt": updated, "who": who, "data": json.loads(data)})
        if "fav" in have:
            for a, t in db.execute("SELECT account, thread FROM fav"):
                _put(_fav_file(a, t), {"account": a, "thread": t})
        for n in have:                       # only after every row is on disk
            db.execute(f"DROP TABLE {n}")
        db.commit()


# Must stay last: the catch-all would shadow /api/*.
try:
    from rackstore.store import mount_spa
    mount_spa(app, DIST, name="mail")
except Exception:                             # no build yet (tests): the API alone
    pass
