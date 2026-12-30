"""mail backend — reading the host's copy of the mail, and sending (stage 3).

Who may enter: the portal account named `admin` (MAIL_OWNER), and the one other manager
account it names in the settings (none at first), who may do everything admin may, the settings
included. Everyone else, managers included, gets
403. (The portal has two roles, user and manager; "admin" is an account, not a role.)

More than one mailbox: each further project of the service is one more backend with a mailbox of its
own, under <accounts folder>/projects/<random id>/ — accounts, passwords, inbound key, mail DB,
drafts, everything. The project folder holds only that id (`.mailbox`: a dot file, so portal sync
leaves it on this host); a project deleted and made again under the same name gets an empty one.
Such a mailbox has one owner, any portal account, named by MAIL_OWNER, who does not see into it by
naming them; until then nobody enters. The first project (MAIL_FIRST, "mail") is as it always was.
The mail DB lives outside the portal's data folder (MAIL_DATA_DIR), so portal sync and
backups never carry it; each host fetches its own copy from the mail server.
Reading never writes to the mail server. Sending hands a mail to the address's own SMTP
server once, ten seconds after it was asked for (so it can be called back), and files a copy
in Sent. Logs carry counts and error names only.
"""
import base64
import datetime
import hashlib
import hmac
import json
import logging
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

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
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
PROJECT = os.environ.get("PORTAL_PROJECT") or ""
OTHER = bool(PROJECT) and PROJECT != (os.environ.get("MAIL_FIRST") or "mail")


def _box_id(folder):
    """This project's mailbox id, made at its first start."""
    f = folder / ".mailbox"
    try:
        with open(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(secrets.token_hex(8))
    except FileExistsError:
        pass
    got = f.read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{16}", got):          # never a path out of the projects folder
        raise RuntimeError("bad mailbox id")
    return got


if OTHER:                                     # everything this project has is in its own box
    BOX = ACCOUNTS.parent / "projects" / _box_id(Path(os.environ["PORTAL_PROJECT_DATA"]))
    ACCOUNTS, DATA, SHARED = BOX / "accounts.json", BOX / "data", BOX / "data" / "shared"
EVERY = 120                                   # seconds between fetches
DELAY = 5                                     # seconds a mail waits before it goes: time to call it back
# ponytail: a fetch every two minutes; hold an IDLE connection when two minutes is too slow.
BOXES = {"inbox": ("all", "\\Inbox"), "sent": ("all", "\\Sent"), "all": ("all", None),
         "trash": ("trash", None), "junk": ("junk", None)}
STATUS = {"at": None, "error": None, "stored": 0}
WAKE = threading.Event()


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _accounts(strict=False):
    """strict: for a save — a file that is there but does not read is an error, not "no accounts"
    (written back as such, every other account's line would be gone)."""
    try:
        return json.loads(ACCOUNTS.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        if strict:
            raise HTTPException(503, "계정 파일을 읽지 못했습니다. 잠시 뒤 다시 해 주세요.") from None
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


def _is(me, name, any_role=False):
    # a token another service asked for on someone's behalf (via) is not that person at the screen
    return bool(name) and not me.get("via") and (any_role or (me.get("role") or "").lower() == "manager") \
        and (me.get("username") or "") == name


def _may(me):
    # a further mailbox's owner need not be a portal manager: the portal's project grant lets them in
    owner = _access().get("owner") if OTHER else OWNER
    return _is(me, owner, OTHER) or _is(me, _access().get("manager"), OTHER)


def _make_box():
    """The box's folders, ours alone (mkdir's mode does not reach the parents it makes)."""
    if OTHER and not locked():
        for d in (BOX.parent, BOX, DATA):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            d.chmod(0o700)


def admin(me: dict = Depends(signed_in)) -> dict:
    """The settings: the same two accounts, and open while the mail folder still waits for approval."""
    if locked():
        raise HTTPException(503, LOCKED_SAYS)
    if not _may(me):
        raise HTTPException(403, "이 서비스는 정해진 계정만 들어갈 수 있습니다.")
    return me


def allowed(me: dict = Depends(signed_in)) -> dict:
    if locked():
        raise HTTPException(503, LOCKED_SAYS)
    if not _may(me):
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


LOOP = []


def _start_loop(ready):
    """Once: at the start where there are accounts, else when the first one is named on the screen."""
    if not LOOP:
        LOOP.append(threading.Thread(target=_loop, args=(ready,), daemon=True))
        LOOP[0].start()


@asynccontextmanager
async def lifespan(_app):
    ready = not locked()
    if ready:                                 # first, alone: two openers making the file at once collide
        move_out()
        resume()
    if MARK or _accounts():                   # a host with no accounts set up fetches nothing
        _start_loop(ready)
    yield


app = FastAPI(title="mail", lifespan=lifespan)


@app.get("/api/me")
def me_(me: dict = Depends(allowed)) -> dict:
    with _db() as db:
        counts = dict(db.execute("SELECT f.role, count(m.id) FROM folder f LEFT JOIN message m "
                                 "ON m.account=f.account AND m.folder=f.name GROUP BY f.role"))
    return {"addresses": [a["user"].lower() for a in _accounts() if "@" in a.get("user", "")],
            "manager": _access().get("manager") or "",
            "status": STATUS, "counts": counts, "tagColors": _tag_colors(), "inbound": IN_KEY.is_file(), "further": OTHER}


@app.post("/api/sync")
def sync_now(_: dict = Depends(allowed)) -> dict:
    WAKE.set()
    return {"ok": True}


# ── mail handed to us straight ───────────────────────────────────────────────
# Whoever receives mail for our own domain (a Cloudflare Email Worker: cloudflare/inbound-worker.js)
# posts each one here whole. It is not a person, so it shows a key instead of a portal login; the
# portal lets a bearer that is not its own through for the service to judge (proxy.machine_caller).
# No key file: the door is shut. The key lives beside the accounts (inside the encrypted folder).
IN_KEY = ACCOUNTS.parent / "inbound.key"
IN_MAX = 26 << 20                             # Cloudflare takes 25 MiB at most
ADDR = re.compile(r"[^\s<>@,;]{1,64}@[A-Za-z0-9.-]{1,253}")


def _take(raw):
    with _db() as db:
        return sync.take(db, raw)


@app.post("/api/inbound")
async def inbound(request: Request) -> dict:
    if locked():                              # 503: the sender's server keeps it and tries again
        raise HTTPException(503, LOCKED_SAYS)
    try:
        key = IN_KEY.read_text().strip()
    except OSError:
        key = ""
    if not key:
        raise HTTPException(404, "직접 받기가 꺼져 있습니다.")
    got = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got.encode(), key.encode()):
        raise HTTPException(401, "열쇠가 맞지 않습니다.")
    if int(request.headers.get("content-length") or 0) > IN_MAX:
        raise HTTPException(413, "메일이 너무 큽니다.")
    raw = await request.body()
    if not raw.strip() or len(raw) > IN_MAX:
        raise HTTPException(413 if raw.strip() else 400, "메일이 비었거나 너무 큽니다.")
    rcpt = request.headers.get("x-rcpt") or ""            # who it was for, as the sending server named them
    if ADDR.fullmatch(rcpt):
        raw = f"Delivered-To: {rcpt}\r\n".encode() + raw
    new = await run_in_threadpool(_take, raw)
    _audit("inbound", f"taken {len(raw)} bytes, new={int(new)}")
    return {"new": new}


@app.post("/api/inbound-key")
def new_inbound_key(me: dict = Depends(admin)) -> dict:
    """Make the key anew and show it this once (it goes into the Worker's secret). The old one stops working."""
    key = secrets.token_urlsafe(32)
    tmp = IN_KEY.with_name(IN_KEY.name + ".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(key)
    os.replace(tmp, IN_KEY)
    _audit(me.get("username") or "", "inbound key made anew")
    return {"key": key}


@app.delete("/api/inbound-key")
def drop_inbound_key(me: dict = Depends(admin)) -> dict:
    IN_KEY.unlink(missing_ok=True)
    _audit(me.get("username") or "", "inbound shut")
    return {"ok": True}


ACCT_NAME = re.compile(r"[a-z0-9]{1,16}")
HOST = re.compile(r"[A-Za-z0-9.-]{1,253}")


def _has_password(a) -> bool:
    if a.get("password_file"):
        try:
            return Path(a["password_file"]).expanduser().stat().st_size > 0
        except OSError:
            return False
    return bool(a.get("keychain_service") or "password" in a)


def _shown(a) -> dict:
    """An account as the screen may see it: never the password, nor where it is kept."""
    return {**{k: a[k] for k in ("name", "user", "login", "from_name", "smtp_host", "smtp_port", "smtp_mode", "imap_host", "imap_port")
               if a.get(k) is not None}, "keychain": bool(a.get("keychain_service")), "local": bool(a.get("local")), "has_password": _has_password(a)}


def _try_login(a) -> str:
    """One login to each server the account names; nothing fetched, nothing sent. Only ever on a save that
    brought a password — a wrong one tried again and again locks an account."""
    try:
        if a.get("imap_host"):
            sync.connect(a).logout()
        if a.get("smtp_host"):
            s = send._smtp(a)
            s.login(a.get("login", a["user"]), sync._password(a))
            s.quit()
        return "ok"
    except Exception as e:
        return type(e).__name__


@app.get("/api/accounts")
def accounts_(_: dict = Depends(admin)) -> dict:
    return {"accounts": [_shown(a) for a in _accounts()]}


@app.put("/api/accounts/{name}")
def set_account(name: str, body: dict = Body(...), me: dict = Depends(admin)) -> dict:
    """Make or change one account. A password given here goes straight into a 600 file beside the
    accounts file (inside the encrypted folder, where there is one) and is never read back out."""
    if not ACCT_NAME.fullmatch(name):
        raise HTTPException(400, "계정 이름은 영문 소문자와 숫자 16자까지입니다.")
    text = lambda k: str(body.get(k) or "").strip()          # noqa: E731
    user, login, shown, smtp, imap, mode = (text(k) for k in ("user", "login", "from_name", "smtp_host", "imap_host", "smtp_mode"))
    if "@" not in user or len(user) > 254 or any(c.isspace() for c in user + login):
        raise HTTPException(400, "주소와 로그인 아이디에는 빈칸을 쓸 수 없고, 주소에는 @가 있어야 합니다.")
    if len(shown) > 80 or any(c in shown for c in "\r\n"):
        raise HTTPException(400, "보내는 이름이 너무 깁니다.")
    if not HOST.fullmatch(smtp) or (imap and not HOST.fullmatch(imap)) or mode not in ("ssl", "starttls"):
        raise HTTPException(400, "서버 이름이나 암호화 방식이 맞지 않습니다.")
    try:
        port = int(body.get("smtp_port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not 0 < port < 65536:
        raise HTTPException(400, "포트 번호가 맞지 않습니다.")
    password = str(body.get("password") or "")
    accts = _accounts(strict=True)
    a = next((x for x in accts if x.get("name") == name), None)
    if a is None:
        a = {"name": name}
        accts.append(a)
    if password and a.get("keychain_service"):
        raise HTTPException(400, "이 계정의 비밀번호는 이 컴퓨터의 키체인에 있습니다. 키체인에서 바꿉니다.")
    if password != password.strip() or any(c in password for c in "\r\n"):
        raise HTTPException(400, "비밀번호는 한 줄이고, 앞뒤에 빈칸이 없어야 합니다.")
    # Where it logs in, or as whom, changed: the kept password was given for the old place and must not go to the new one.
    moved = _has_password(a) and any((a.get(k) or "") != v for k, v in
                                     (("user", user), ("login", login), ("smtp_host", smtp), ("imap_host", imap), ("smtp_port", port)))
    if moved and a.get("keychain_service"):
        raise HTTPException(400, "키체인을 쓰는 계정은 주소·아이디·서버를 여기서 바꿀 수 없습니다. 끊고 새로 넣습니다.")
    if moved and not password:
        raise HTTPException(400, "주소·아이디·서버를 바꾸면 비밀번호를 다시 넣어야 합니다.")
    a.update(user=user, from_name=shown, smtp_host=smtp, smtp_port=port, smtp_mode=mode)
    for k, v in (("login", login), ("imap_host", imap)):
        if v:
            a[k] = v
        else:
            a.pop(k, None)
    a["send_only"] = not imap
    a["local"] = not imap and bool(body.get("local"))     # the Sent copy stays on this host (sync.take), not in Gmail
    if imap:
        a.setdefault("imap_port", 993)
    if password:
        f = ACCOUNTS.parent / "secrets" / name
        f.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        f.parent.chmod(0o700)                    # one made by hand may be wider
        tmp = f.with_name(f".{name}.{secrets.token_hex(4)}")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(password + "\n")
        os.replace(tmp, f)
        a.pop("password", None)
        a["password_file"] = str(f)
    _put(ACCOUNTS, accts)
    _audit(me.get("username") or "", f"account '{name}' saved" + (", password replaced" if password else ""))
    _start_loop(True)                            # the first account of a host that had none
    WAKE.set()
    return {**_shown(a), "login_test": _try_login(a) if password else None}


@app.delete("/api/accounts/{name}")
def drop_account(name: str, me: dict = Depends(admin)) -> dict:
    """Cut an account off: its line, its password file and this host's copies of its mail go.
    The mail itself stays on the mail server; naming the account again fetches it back."""
    accts = _accounts(strict=True)
    a = next((x for x in accts if x.get("name") == name), None)
    if a is None:
        raise HTTPException(404, "그 계정이 없습니다.")
    with _db() as db:
        if db.execute("SELECT 1 FROM outbox WHERE account=? AND state IN ('queued', 'sending')", (name,)).fetchone():
            raise HTTPException(409, "이 계정으로 보내는 중인 메일이 있습니다. 끝난 뒤에 끊습니다.")
        _put(ACCOUNTS, [x for x in accts if x is not a])       # first: the fetch loop must not bring them back
        gone = db.execute("DELETE FROM message WHERE account=?", (name,)).rowcount
        db.execute("DELETE FROM folder WHERE account=?", (name,))
        db.commit()
    f = ACCOUNTS.parent / "secrets" / name
    if a.get("password_file") == str(f):                       # only the file this screen made
        f.unlink(missing_ok=True)
    _audit(me.get("username") or "", f"account '{name}' cut off, {gone} copies removed")
    return {"removed": gone}


@app.put("/api/manager")
def set_manager(body: dict = Body(...), me: dict = Depends(admin)) -> dict:
    """The one manager account that may enter besides admin ('' for none). Kept on this host only."""
    name = str(body.get("manager") or "").strip()
    if len(name) > 80 or "," in name or not name.isprintable():          # a name may hold spaces ("Gildong Hong")
        raise HTTPException(400, "계정 이름 하나만 적습니다.")
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    was = _access().get("manager") or ""
    _put(DATA / "access.json", {**_access(), "manager": name})
    _audit(me.get("username") or "", f"manager: '{was}' -> '{name}'")
    return {"manager": name}


# ── who a further mailbox belongs to ─────────────────────────────────────────
def host_owner(me: dict = Depends(signed_in)) -> dict:
    """MAIL_OWNER, on a further mailbox: may name its owner, which shows them nothing of it."""
    if locked():
        raise HTTPException(503, LOCKED_SAYS)
    if not OTHER or not _is(me, OWNER):
        raise HTTPException(403, "이 서비스는 정해진 계정만 들어갈 수 있습니다.")
    return me


def _unused():
    # once an account or a draft is in it the owner stays: renaming would hand one person's mail to another
    return not ACCOUNTS.exists() and not any((SHARED / "drafts").glob("*.json"))


@app.get("/api/owner")
def owner_(_: dict = Depends(host_owner)) -> dict:
    return {"project": PROJECT, "owner": _access().get("owner") or "", "free": _unused()}


@app.put("/api/owner")
def set_owner(body: dict = Body(...), me: dict = Depends(host_owner)) -> dict:
    name = str(body.get("owner") or "").strip()
    if len(name) > 80 or "," in name or not name.isprintable():          # a name may hold spaces ("Gildong Hong")
        raise HTTPException(400, "계정 이름 하나만 적습니다.")
    if not _unused():
        raise HTTPException(409, "이미 쓰고 있는 메일함은 주인을 바꿀 수 없습니다. 프로젝트를 지우고 새로 만듭니다.")
    _make_box()
    _put(DATA / "access.json", {"owner": name})
    _audit(me.get("username") or "", f"owner: '{name}'")
    return {"project": PROJECT, "owner": name, "free": True}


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
    # how long the conversation is, whichever box shows it: my answers count too (All Mail holds them)
    whole = (lambda what, here: f"(SELECT {what} FROM message x JOIN folder f ON f.account=x.account AND f.name=x.folder "
             f"AND f.role='all' WHERE x.account=m.account AND x.thread=m.thread)" if BOXES[box][0] == "all" else here)
    whole = whole("count(*)", "count(*)") + ", " + whole("sum(x.has_attach)", "sum(m.has_attach)")
    # the columns beside max() are those of the newest mail of each thread (SQLite's rule)
    sql = (f"SELECT m.account, m.thread, count(*), max(m.internaldate), m.subject, m.sender, m.recipients, "
           f"substr(m.body_text, 1, 160), sum(m.flags NOT LIKE '%\\Seen%'), sum(m.has_attach), m.cc, m.labels, "
           f"sum(m.flags LIKE '%\\Flagged%'), {whole}, m.from_addr "
           f"FROM message m WHERE {where} GROUP BY m.account, m.thread "
           f"HAVING max(m.internaldate) < ? ORDER BY max(m.internaldate) DESC LIMIT ?")
    with _db() as db:
        rows = db.execute(sql, (*p, before or "9", limit + 1)).fetchall()
    mine, favs = set(_senders()), _favs()
    has = lambda line: any(a.lower() in mine for _n, a in getaddresses([line or ""]))   # noqa: E731
    # for one person only: To and Cc name a single address, and it is mine or the mail is mine (not a list's address)
    def solo(r):
        to = [a.lower() for _n, a in getaddresses([r[6] or "", r[10] or ""]) if a]
        return len(to) == 1 and (to[0] in mine or (r[15] or "").lower() in mine)
    out = [{"account": r[0], "thread": r[1], "count": r[13], "date": r[3], "subject": r[4], "sender": r[5],
            "recipients": r[6], "cc": r[10], "snippet": " ".join((r[7] or "").split()), "unread": r[8], "attach": bool(r[9]), "files": r[14] or 0, "solo": solo(r),
            # how the newest mail reached me: named in To, in Cc, or neither (a list, a hidden copy, a forward)
            "star": bool(r[12]), "fav": (r[0], r[1]) in favs,
            "kind": "to" if has(r[6]) else "cc" if has(r[10]) else "",
            "tags": [x for x in json.loads(r[11] or "[]") if not x.startswith("\\")]}       # Gmail's own (\Inbox, \Sent) left out
           for r in rows[:limit]]
    # ponytail: the cursor is the last date shown; threads sharing that very second are skipped.
    return {"threads": out, "more": out[-1]["date"] if len(rows) > limit else ""}


@app.get("/api/badge")
def badge(_: dict = Depends(allowed)) -> dict:
    """The number on the service's icon: conversations in the inbox with a mail not read."""
    where, p = _where("inbox", "", "")
    with _db() as db:
        (n,) = db.execute(f"SELECT count(*) FROM (SELECT 1 FROM message m WHERE {where} AND m.flags NOT LIKE '%\\Seen%' "
                          "GROUP BY m.account, m.thread)", p).fetchone()
    return {"count": n}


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
            "parts": None if page else mailparse.fold_text(text or ""),
            "files": [{k: f[k] for k in ("n", "name", "type", "size")} for f in files
                      if not (f["cid"] and f["type"].startswith("image/") and page)]}


@app.get("/api/message/{mid}/text")
def message_text(mid: int, _: dict = Depends(allowed)) -> dict:
    """One mail as plain words (an HTML mail read down to its text) and its files' names: for an agent."""
    text, htm, files = _raw(mid)
    if htm is not None and not (text or "").strip():
        text = mailparse.clean_html(htm, False, files)[1]
    shown = [f for f in files if not f["cid"]]
    return {"text": text or "", "files": [f["name"] for f in shown], "ns": [f["n"] for f in shown]}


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
    sigs = _signatures()
    sig = lambda a: f"\n\n-- \n{sigs[a]}" if sigs.get(a) else ""   # noqa: E731
    if not mid or mode not in ("reply", "all", "forward"):
        out["text"] = sig(out["from"])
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
                   text=sig(out["from"]) + "\n\n---------- 전달된 메일 ----------\n" + "".join(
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
               text=sig(out["from"]) + "\n\n" + ", ".join(x for x in (head("Date"), head("From")) if x) + f":\n{quoted}\n")
    return out


def _go(oid):
    """Hand one waiting mail over, once. Called by its timer."""
    with _db() as db:
        took = db.execute("UPDATE outbox SET state='sending' WHERE id=? AND state='queued'", (oid,)).rowcount
        db.commit()
        if not took:                            # called back meanwhile, or already taken
            return
        name, rcpt, raw, kept, who = db.execute("SELECT account, rcpt, raw, kept, who FROM outbox WHERE id=?", (oid,)).fetchone()
    accts = _accounts()
    acct = next((a for a in accts if a.get("name") == name), None)
    state, err = "sent", None
    try:
        if acct is None:
            raise send.Refused("NoAccount")
        send.deliver(acct, raw, json.loads(rcpt))
        if acct.get("send_only"):               # its server keeps no Sent folder for us
            try:
                if acct.get("local"):           # an address of our own domain: its mail lives here, so does the copy
                    with _db() as db:
                        sync.take(db, kept, sent=True)
                else:
                    box = next(a for a in accts if a.get("imap_host"))
                    # Written to the box itself: the mail arrives there and Gmail marks it both received and sent.
                    # A copy put in first (same Message-ID) kept it out of the inbox.
                    if str(box.get("user", "")).lower() not in {a.lower() for a in json.loads(rcpt)}:
                        send.keep_copy(box, kept)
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
    if state == "sent" and str(who).startswith("mcp:") and "#" in str(who):   # an agent's: no screen is there to tidy
        _draft_file(who.rsplit("#", 1)[1]).unlink(missing_ok=True)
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
                                     str(body.get("text") or ""), files, reply,
                                     mailparse.outgoing(body.get("html")))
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


# ── an agent sending (MCP) ───────────────────────────────────────────────────
# Mail is text anybody can send us, and it may ask a reading agent to send something on. So an agent sends
# only when a person switched it on here, only a draft, only to addresses already written to, a few an hour.
MCP_HOURLY = 5
# ponytail: one lock in this one process (uvicorn runs one worker): "not sent yet, under five" and the outbox row
# that says so happen as one step. More workers would need the database to hold it.
_MCP_ONE = threading.Lock()


def _mcp_send_on():
    return (DATA / "mcp-send").is_file()


def _mcp_unattended():                      # sends drafts nobody has opened yet
    return _mcp_send_on() and (DATA / "mcp-unattended").is_file()


@app.get("/api/mcp-send")
def mcp_send_(_: dict = Depends(admin)) -> dict:
    return {"on": _mcp_send_on(), "unattended": _mcp_unattended()}


@app.put("/api/mcp-send")
def set_mcp_send(body: dict = Body(...), me: dict = Depends(admin)) -> dict:
    for key, name in (("on", "mcp-send"), ("unattended", "mcp-unattended")):
        if key not in body:
            continue
        if body[key]:
            _put(DATA / name, True)
        else:
            (DATA / name).unlink(missing_ok=True)
        _audit(me.get("username"), f"{name} {'on' if body[key] else 'off'}")
    if not _mcp_send_on():                  # switched on again it asks for opened drafts first
        (DATA / "mcp-unattended").unlink(missing_ok=True)
    return mcp_send_(me)


def _written_to():
    """Who the mails in Sent went to, and our own addresses. The From line alone proves nothing: anyone can
    send us a mail "from" us, and its recipients must not become people an agent may write to."""
    mine = list(_senders())
    with _db() as db:
        rows = db.execute(f"SELECT recipients, cc FROM message WHERE from_addr IN ({','.join('?' * len(mine))}) "
                          "AND EXISTS (SELECT 1 FROM json_each(labels) WHERE value=?)", [*mine, "\\Sent"]).fetchall()
    return {a.lower() for r in rows for _n, a in getaddresses([r[0] or "", r[1] or ""])} | set(mine)


@app.post("/api/mcp-send/{did}", status_code=202)
def mcp_send(did: str, me: dict = Depends(allowed)) -> dict:
    if not _mcp_send_on():
        raise HTTPException(403, "에이전트 보내기가 꺼져 있습니다. 주인이 메일 설정에서 켭니다.")
    with _MCP_ONE:
        d = draft(did, me)
        if not d.get("by"):                     # mail_draft signs what it makes; a person's own draft is theirs to send
            raise HTTPException(403, "에이전트가 만든 임시저장만 보냅니다. 나머지는 주인이 화면에서 보냅니다.")
        if not _mcp_unattended() and not json.loads(_draft_file(did).read_text()).get("seen"):
            raise HTTPException(403, "주인이 화면에서 아직 열어 보지 않은 임시저장입니다. 한 번 열어 본 뒤에 보냅니다.")
        with _db() as db:                       # one draft goes once: not again while it waits, or if it may have gone
            if db.execute("SELECT 1 FROM outbox WHERE who LIKE ? AND state IN ('queued','sending','sent','unknown')",
                          (f"mcp:%#{did}",)).fetchone():
                raise HTTPException(409, "이 임시저장은 이미 보냈거나 보내는 중입니다.")
        try:
            rcpt = [a.lower() for k in ("to", "cc", "bcc") for _n, a in send.addrs(str(d.get(k) or ""))]
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        new = sorted(set(rcpt) - _written_to())
        if new:
            raise HTTPException(403, f"한 번도 보낸 적 없는 주소가 있습니다({len(new)}개). 임시보관함에 두었으니 주인이 화면에서 보냅니다.")
        with _db() as db:
            lately = db.execute("SELECT count(*) FROM outbox WHERE who LIKE 'mcp:%' AND state!='cancelled' AND send_at>?",
                                (time.time() - 3600,)).fetchone()[0]
        if lately >= MCP_HOURLY:
            raise HTTPException(429, f"에이전트 보내기는 한 시간에 {MCP_HOURLY}통까지입니다.")
        # files travel as the screen would send them: our own, and the ticked ones of a forwarded mail
        return send_mail({**d, "files": d.get("own") or [], "forward_files": d.get("keep") or []},
                         {"username": f"mcp:{d['by']}#{did}"})


# ── signatures: one a sending address, travelling with the drafts ─────────────

def _signatures() -> dict:
    try:
        got = json.loads((SHARED / "signatures.json").read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in got.items() if v} if isinstance(got, dict) else {}


@app.get("/api/signatures")
def signatures(_: dict = Depends(allowed)) -> dict:
    return _signatures()


@app.put("/api/signatures")
def set_signatures(body: dict = Body(...), _: dict = Depends(allowed)) -> dict:
    """{address: text}; an empty text takes that one away."""
    got = {**_signatures(), **{str(k).lower(): str(v).replace("\r", "").strip()[:2000] for k, v in body.items()}}
    _put(SHARED / "signatures.json", {k: v for k, v in got.items() if v})
    return _signatures()


# ── favourites: kept here only ───────────────────────────────────────────────

def _put(path, obj):
    """Write one shared record whole: beside it first, then in its place."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _tag_colors() -> dict:
    """{label: [background, text]} — Gmail keeps a label's colour out of IMAP, so it is kept here, by hand.
    ponytail: a file edited by hand (one for both hosts, it travels with the drafts); a picker when asked for."""
    try:
        got = json.loads((SHARED / "tag-colors.json").read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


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


# ── links to the records of other services (racklist linked.js) ──────────────
# A conversation is one record, its id "account:thread". The links are ours to keep, a small file each.

def _linked_at(rid):
    """(account, thread, the file) of an id that names a conversation here."""
    account, _sep, thread = str(rid or "").partition(":")
    with _db() as db:
        there = db.execute("SELECT 1 FROM message WHERE account=? AND thread=? LIMIT 1", (account, thread)).fetchone()
    if not there:
        raise HTTPException(404, "그런 대화가 없습니다.")
    return account, thread, SHARED / "linked" / (hashlib.sha1(f"{account}\0{thread}".encode()).hexdigest()[:16] + ".json")


@app.get("/api/linkable")
def linkable(q: str = "", _: dict = Depends(allowed)) -> dict:
    """Conversations another service may link to, the newest first; searched as the list is."""
    where, p = _where("all", "", q)
    with _db() as db:
        rows = db.execute(f"SELECT m.account, m.thread, max(m.internaldate), m.subject FROM message m WHERE {where} "
                          "GROUP BY m.account, m.thread ORDER BY max(m.internaldate) DESC LIMIT 40", p).fetchall()
    return {"items": [{"id": f"{r[0]}:{r[1]}", "label": r[3] or "(제목 없음)", "date": r[2]} for r in rows]}


@app.get("/api/linked")
def linked(id: str = "", _: dict = Depends(allowed)) -> dict:
    f = _linked_at(id)[2]
    try:
        return {"linked": json.loads(f.read_text())["linked"]}
    except (OSError, ValueError, KeyError):
        return {"linked": []}


@app.put("/api/linked")
def put_linked(body: dict = Body(...), _: dict = Depends(allowed)) -> dict:
    """The whole list, replaced."""
    account, thread, f = _linked_at(body.get("id"))
    got = body.get("linked")
    if not isinstance(got, list) or len(got) > 200 or not all(isinstance(x, dict) for x in got):
        raise HTTPException(400, "연결 목록이 맞지 않습니다.")
    links = [{k: str(x.get(k) or "")[:500] for k in ("svc", "proj", "id", "label")} for x in got]
    if not all(x["svc"] and x["id"] for x in links):
        raise HTTPException(400, "연결 목록이 맞지 않습니다.")
    if links:
        _put(f, {"account": account, "thread": thread, "linked": links})
    else:
        f.unlink(missing_ok=True)
    return {"linked": links}


# ── read marks, archive, trash ───────────────────────────────────────────────

def _label_name(v) -> str:
    """A Gmail label as typed here: a/b/c, no part empty, nothing Gmail keeps for itself."""
    name = unicodedata.normalize("NFC", str(v or "")).strip()
    if (not name or len(name) > 100 or name[0] == "\\" or any(c in name for c in '"\\') or any(ord(c) < 32 for c in name)
            or any(not part or part != part.strip() for part in name.split("/"))
            or name.split("/")[0].lower() in ("[gmail]", "[google mail]", "inbox")):     # Gmail's own folders
        raise HTTPException(400, "태그 이름이 맞지 않습니다.")
    return name


@app.get("/api/addresses")
def addresses_(q: str = "", _: dict = Depends(allowed)) -> dict:
    """Who has been written to or heard from, matching what is being typed: for the address fields.
    Those we wrote to count most; junk and trash do not count at all.
    ponytail: read from the newest 3000 matching mails at each keystroke; an address table if that gets slow."""
    q = unicodedata.normalize("NFC", q).strip()
    if not q:
        return {"addresses": []}
    with _db() as db:
        mine = {a.get("user", "").lower() for a in _accounts()}
        rows = db.execute(
            "SELECT m.sender, m.recipients, m.cc, m.from_addr FROM message m "
            "LEFT JOIN folder f ON f.account=m.account AND f.name=m.folder "
            "WHERE coalesce(f.role,'') NOT IN ('junk','trash') AND (" +
            " OR ".join(f"m.{c} LIKE ? ESCAPE '\\'" for c in ("sender", "recipients", "cc")) +
            ") ORDER BY m.internaldate DESC LIMIT 3000", [_like(q)] * 3).fetchall()
    found, need = {}, q.lower()
    for sender, to, cc, from_addr in rows:
        weight = 5 if (from_addr or "") in mine else 1
        for name, addr in getaddresses([sender or "", to or "", cc or ""]):
            key = addr.lower()
            if "@" not in key or key in mine or need not in f"{name} {key}".lower():
                continue
            had = found.setdefault(key, [0, "", addr])
            had[0] += weight
            had[1] = had[1] or re.sub(r'["<>;\s]+', " ", name).strip()       # the newest name it went by
    out = []
    for _n, name, addr in sorted(found.values(), key=lambda v: -v[0])[:8]:
        if re.search(r"[^\w \-]", name):
            name = f'"{name}"'
        out.append(f"{name} <{addr}>" if name and name.strip('"').lower() != addr.lower() else addr)
    return {"addresses": out}


@app.get("/api/labels")
def labels_(_: dict = Depends(allowed)) -> dict:
    """Every label our copies carry, Gmail's own left out."""
    with _db() as db:
        got = [v for (v,) in db.execute("SELECT DISTINCT j.value FROM message m, json_each(m.labels) j") if not v.startswith("\\")]
    return {"labels": sorted(got, key=str.lower)}


COLOR = re.compile(r"#[0-9a-fA-F]{6}")


@app.put("/api/tag-colors")
def set_tag_color(body: dict = Body(...), _: dict = Depends(allowed)) -> dict:
    """One label's colour, [background, text]; none to take it away."""
    label, c = _label_name(body.get("label")), body.get("color")
    f = SHARED / "tag-colors.json"
    if f.exists():                               # there but unreadable (a sync mid-write): saving now would drop the rest
        try:
            json.loads(f.read_text())
        except (OSError, ValueError):
            raise HTTPException(503, "색 파일을 읽지 못했습니다. 잠시 뒤 다시 해 주세요.") from None
    colors = _tag_colors()
    if c is None:
        colors.pop(label, None)
    elif isinstance(c, list) and len(c) == 2 and all(isinstance(x, str) and COLOR.fullmatch(x) for x in c):
        colors[label] = c
    else:
        raise HTTPException(400, "색이 맞지 않습니다.")
    _put(SHARED / "tag-colors.json", colors)
    return {"tagColors": colors}


@app.post("/api/mark")
def mark(body: dict = Body(...), me: dict = Depends(allowed)) -> dict:
    """Do one thing to mails, on the mail server first and then in our copy:
    read, unread, archive (out of the inbox), inbox (back into it), trash (Gmail keeps it 30 days)."""
    action = body.get("action")
    label = None
    if action in ("label", "unlabel"):
        label = _label_name(body.get("label"))
    elif action not in sync.ACTS:
        raise HTTPException(400, "그런 동작이 없습니다.")
    try:
        ids = sorted({int(i) for i in body.get("ids") or []})[:500]
    except (TypeError, ValueError):
        raise HTTPException(400, "메일 번호가 아닙니다.") from None
    # whole conversations, named from the list: one (`thread`), or the ones picked (`threads`)
    ats = body.get("threads") if isinstance(body.get("threads"), list) else [body.get("thread")]
    ats = [a for a in ats if isinstance(a, dict)]
    if ats:
        ids = []
        with _db() as db:
            for at in ats:
                got = [i for (i,) in db.execute(
                    "SELECT m.id FROM message m JOIN folder f ON f.account=m.account AND f.name=m.folder AND f.role='all' "
                    "WHERE m.account=? AND m.thread=? ORDER BY m.internaldate", (str(at.get("account")), str(at.get("thread"))))]
                ids += got[-1:] if action in ("star", "unread") else got   # a star, or unread, goes on the newest mail, as in Gmail
        if len(ids) > 500:                      # never some of them quietly
            raise HTTPException(400, "한 번에 500통까지만 됩니다.")
        ids.sort()
    with _db() as db:
        rows = db.execute(f"SELECT id, account, folder, uid, flags, labels FROM message WHERE id IN ({','.join('?' * len(ids))})",
                          ids).fetchall() if ids else []
    accts = {a.get("name"): a for a in _accounts() if a.get("imap_host")}
    known = labels_()["labels"] if action == "label" else ()
    done = 0
    for name in sorted({r[1] for r in rows}):
        mine = [r for r in rows if r[1] == name]
        places = {}
        for r in mine:
            places.setdefault(r[2], []).append(r[3])
        ours = name == sync.DIRECT              # handed to us straight: no mail server holds it, this copy is all
        try:
            ours or sync.act(accts[name], places, action, label, make=label not in known)
        except Exception as e:                  # nothing changed here either: the two stay alike
            code = re.search(r"\[([A-Z-]+)\]", str(e))        # the server's code only: its text could quote mail
            logging.getLogger("uvicorn.error").warning("mark %s: %s errno=%s code=%s uids=%d", action, type(e).__name__,
                                                       getattr(e, "errno", None), code and code[1], sum(map(len, places.values())))
            raise HTTPException(502, f"메일 서버에서 바꾸지 못했습니다 ({type(e).__name__}).") from None
        with _db() as db:
            for mid, _a, folder, _u, flags, labels in mine:
                fl, lb = set((flags or "").split()), json.loads(labels or "[]")
                moved = action == "trash" or (action == "inbox" and folder not in
                                              {n for (n,) in db.execute("SELECT name FROM folder WHERE role='all' AND account=?", (name,))})
                if ours and action in ("trash", "inbox"):      # the move is made here, and nothing is ever deleted
                    db.execute("UPDATE message SET folder=? WHERE id=?", ("trash" if action == "trash" else "inbox", mid))
                    moved = False
                if moved:                       # it left this folder; the next fetch finds it where it went
                    db.execute("DELETE FROM message WHERE id=?", (mid,))
                    continue
                if label:
                    lb = [x for x in lb if x != label] + ([label] if action == "label" else [])
                how, what = sync.ACTS.get(action) or ("", "")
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
DRAFT_KEYS = ("from", "to", "cc", "bcc", "subject", "text", "html", "reply_to", "forward_of", "files", "keep", "own", "by")
DRAFT_ID = re.compile(r"[0-9a-z]{1,16}")


def _draft_file(did):
    if not DRAFT_ID.fullmatch(did):
        raise HTTPException(404, "그 임시저장이 없습니다.")
    return SHARED / "drafts" / f"{did}.json"


def _draft_body(body):
    data = {k: body[k] for k in DRAFT_KEYS if k in body}
    if data.get("html"):                    # the editor draws it in our own page: only its own kind of tags
        data["html"] = mailparse.outgoing(data["html"])
    if len(json.dumps(data, ensure_ascii=False)) > 34 << 20:
        raise HTTPException(413, "임시저장하기에 너무 큽니다.")
    return data


@app.get("/api/drafts")
def drafts(_: dict = Depends(allowed)) -> dict:
    out = []
    for rec in _records("drafts"):
        d = rec.get("data") or {}
        out.append({"id": rec.get("id"), "date": rec.get("updatedAt") or rec.get("updated") or "", "who": rec.get("who"), "by": d.get("by") or "", "to": d.get("to") or "",
                    "subject": d.get("subject") or "", "reply_to": d.get("reply_to") or 0, "forward_of": d.get("forward_of") or 0,
                    "snippet": " ".join(str(d.get("text") or "").split())[:160],
                    "attach": bool(d.get("own") or d.get("keep"))})
    return {"drafts": sorted(out, key=lambda x: x["date"], reverse=True)}


@app.get("/api/drafts/{did}")
def draft(did: str, _: dict = Depends(allowed)) -> dict:
    try:
        data = json.loads(_draft_file(did).read_text())["data"]
        if data.get("html"):                # the file may have come by sync: cleaned again on the way out
            data["html"] = mailparse.outgoing(data["html"])
        return data
    except (OSError, ValueError, KeyError):
        raise HTTPException(404, "그 임시저장이 없습니다.") from None


@app.put("/api/drafts/{did}")
def save_draft(did: str, body: dict = Body(...), via: str = "", me: dict = Depends(allowed)) -> dict:
    """Save a mail being written. did 0 makes a new one."""
    data = _draft_body(body)
    who, seen = me.get("username"), False
    if did == "0":
        did = secrets.token_hex(6)          # not a counter: two hosts make drafts without asking each other
    else:
        try:
            old = json.loads(_draft_file(did).read_text())
            who, seen = old.get("who"), bool(old.get("seen")) and not via   # rewritten by an agent: unopened again
        except (OSError, ValueError):
            raise HTTPException(404, "그 임시저장이 없습니다.") from None
    # updatedAt is what portal sync reads when both hosts changed the same draft: the later one stays
    _put(_draft_file(did), {"id": did, "updatedAt": _now(), "who": who, "data": data, **({"seen": True} if seen else {})})
    return {"id": did}


@app.post("/api/drafts/{did}/seen")
def seen_draft(did: str, via: str = "", _: dict = Depends(allowed)) -> dict:
    """The screen says a person has this draft open: what mail_send asks for unless sending unattended."""
    if via:
        raise HTTPException(403, "화면에서만 표시합니다.")
    try:
        rec = json.loads(_draft_file(did).read_text())
    except (OSError, ValueError):
        raise HTTPException(404, "그 임시저장이 없습니다.") from None
    if not rec.get("seen"):
        _put(_draft_file(did), {**rec, "seen": True})       # updatedAt stays: opening is not a change
    return {"seen": True}


@app.delete("/api/drafts/{did}")
def drop_draft(did: str, _: dict = Depends(allowed)) -> dict:
    f = _draft_file(did)
    had = f.is_file()
    f.unlink(missing_ok=True)
    return {"deleted": had}


def move_out():
    """Once, for a file from before: drafts and favourites leave the mail DB for SHARED."""
    _make_box()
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
