"""mail sync — copy mail from IMAP into this host's SQLite file.

Read-only on the server: folders are opened with EXAMINE and bodies fetched with
BODY.PEEK[], so \\Seen never changes. Nothing here stores, deletes or moves on the
server. What is printed carries counts and UIDs only — never subjects, addresses
or bodies.

A Gmail account is synced from its \\All folder (labels come as X-GM-LABELS, so a
mail is stored once), plus \\Trash and \\Junk, which \\All does not hold. Folders
are found by their SPECIAL-USE flag, not by name (the names are localized).
"""
import argparse
import base64
import datetime
import imaplib
import json
import os
import re
import sqlite3
import ssl
import subprocess
import sys
from collections import Counter
from email import policy
from email.parser import BytesParser
from pathlib import Path

import mailparse

ROLES = {"\\All": "all", "\\Trash": "trash", "\\Junk": "junk"}
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
BATCH_MSGS, BATCH_BYTES = 50, 20 << 20        # one FETCH, one transaction
DERIVED = ("message_id", "in_reply_to", "refs", "subject", "sender", "recipients", "cc", "date",
           "from_addr", "rcpt", "body_text", "has_attach", "thread", "pv")
FORWARD_HEADERS = ("Delivered-To", "X-Forwarded-To", "X-Forwarded-For", "X-Original-To", "Resent-From")

# ponytail: the whole message is a BLOB in the DB, so a mail and its row commit together.
# Move raw to files beside the DB if the file grows past what backups handle (several GB).
SCHEMA = """
CREATE TABLE IF NOT EXISTS folder(
  account TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL,
  uidvalidity INTEGER NOT NULL, last_uid INTEGER, backfilled INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(account, name));
-- raw stays the LAST column: SQLite walks a row's whole blob to reach anything stored after it,
-- which made every list wait on the disk (2026-12-22; open_db moves an older file's column once).
CREATE TABLE IF NOT EXISTS message(
  id INTEGER PRIMARY KEY, account TEXT NOT NULL, folder TEXT NOT NULL, uid INTEGER NOT NULL,
  gm_msgid TEXT, gm_thrid TEXT, labels TEXT, flags TEXT, internaldate TEXT, size INTEGER,
  message_id TEXT, in_reply_to TEXT, refs TEXT, subject TEXT, sender TEXT, recipients TEXT, cc TEXT, date TEXT,
  from_addr TEXT, rcpt TEXT, has_attach INTEGER, thread TEXT, pv INTEGER, body_text TEXT,
  raw BLOB NOT NULL,
  UNIQUE(account, folder, uid));
-- mail being written, kept on this host until it is sent or thrown away. data: the compose form as JSON
-- mail on its way out (send.py). state: queued, sending, sent, failed, unknown, cancelled
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, created TEXT NOT NULL, send_at REAL NOT NULL, state TEXT NOT NULL,
  account TEXT NOT NULL, rcpt TEXT NOT NULL, raw BLOB NOT NULL, kept BLOB NOT NULL, error TEXT, who TEXT);
"""
# added after the first version: an older file gets them by ALTER, and its rows by reindex()
LATER = {"from_addr": "TEXT", "rcpt": "TEXT", "body_text": "TEXT", "has_attach": "INTEGER", "thread": "TEXT",
         "pv": "INTEGER"}
INDEX = """
DROP INDEX IF EXISTS message_msgid;
DROP INDEX IF EXISTS message_thrid;
CREATE INDEX IF NOT EXISTS message_thread ON message(account, thread);
CREATE INDEX IF NOT EXISTS message_when ON message(internaldate);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(subject, sender, recipients, body_text,
  content='message', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS message_ai AFTER INSERT ON message BEGIN
  INSERT INTO fts(rowid, subject, sender, recipients, body_text)
  VALUES (new.id, new.subject, new.sender, new.recipients, new.body_text); END;
CREATE TRIGGER IF NOT EXISTS message_ad AFTER DELETE ON message BEGIN
  INSERT INTO fts(fts, rowid, subject, sender, recipients, body_text)
  VALUES ('delete', old.id, old.subject, old.sender, old.recipients, old.body_text); END;
"""


def open_db(path):
    path = Path(path).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))    # a copy of the mail: owner only
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=10000")
    db.executescript(SCHEMA)
    have = {r[1] for r in db.execute("PRAGMA table_info(message)")}
    for col, kind in LATER.items():
        if col not in have:
            db.execute(f"ALTER TABLE message ADD COLUMN {col} {kind}")
    cols = [r[1] for r in db.execute("PRAGMA table_info(message)")]
    if cols[-1] != "raw":
        _raw_last(db, cols)
    db.executescript(INDEX)
    return db


def _raw_last(db, cols):
    """Rewrite the table once with `raw` at the end (see SCHEMA). Ids stay, so the search index still fits."""
    made = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS message("):].split(";")[0] \
        .replace("IF NOT EXISTS message(", "message_new(")
    names = ", ".join(cols)
    db.execute("BEGIN IMMEDIATE")
    try:
        if [r[1] for r in db.execute("PRAGMA table_info(message)")][-1] == "raw":      # another opener did it meanwhile
            db.execute("ROLLBACK")
            return
        db.execute("DROP TRIGGER IF EXISTS message_ai")
        db.execute("DROP TRIGGER IF EXISTS message_ad")
        db.execute(made)
        db.execute(f"INSERT INTO message_new({names}) SELECT {names} FROM message")
        db.execute("DROP TABLE message")
        db.execute("ALTER TABLE message_new RENAME TO message")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("VACUUM")                        # hand the old table's pages back
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")    # the rewrite sits in the WAL until it is folded in


def reindex(db):
    """Derive again every row made by older rules (or by none); returns how many."""
    ids = [i for (i,) in db.execute("SELECT id FROM message WHERE pv IS NOT ?", (mailparse.PV,))]
    sets = ", ".join(f"{c}=:{c}" for c in DERIVED)
    for i in range(0, len(ids), 200):
        with db:
            for mid in ids[i:i + 200]:
                account, folder, uid, thrid, raw = db.execute(
                    "SELECT account, folder, uid, gm_thrid, raw FROM message WHERE id=?", (mid,)).fetchone()
                db.execute(f"UPDATE message SET {sets} WHERE id=:id",
                           {"id": mid, **mailparse.derive(raw, thrid, f"{account}/{folder}/{uid}")})
    if ids:
        with db:
            db.execute("INSERT INTO fts(fts) VALUES('rebuild')")    # no update trigger: the index is made anew
    return len(ids)


def mutf7(s):
    """IMAP's modified UTF-7 (folder and label names) to text."""
    return re.sub(r"&([^-]*)-", lambda m: "&" if not m[1] else
                  base64.b64decode(m[1].replace(",", "/") + "===").decode("utf-16-be", "replace"), s)


def to_mutf7(s):
    """Text to IMAP's modified UTF-7: what a label is called on the wire."""
    out, run = [], []

    def flush():
        if run:
            out.append("&" + base64.b64encode("".join(run).encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-")
            run.clear()
    for c in s:
        if " " <= c <= "~":
            flush()
            out.append("&-" if c == "&" else c)
        else:
            run.append(c)
    flush()
    return "".join(out)


def _loopback(host):
    return host in ("127.0.0.1", "localhost", "::1")


def _password(acct):
    if "password" in acct:                      # test servers only
        if not all(_loopback(acct[k]) for k in ("imap_host", "smtp_host") if acct.get(k)):
            raise ValueError("설정 파일에 적힌 비밀번호는 이 컴퓨터 안의 테스트 서버에만 씁니다.")
        return acct["password"]
    if acct.get("password_file"):               # hosts without a keychain: a 600 file outside the repo
        return Path(acct["password_file"]).expanduser().read_text().strip()
    r = subprocess.run(["security", "find-generic-password", "-a", acct["user"], "-s", acct["keychain_service"], "-w"],
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("키체인에 비밀번호가 없음")
    return r.stdout.rstrip("\n")


def connect(acct):
    host, port = acct["imap_host"], acct.get("imap_port", 993)
    if acct.get("imap_ssl", True):
        # imaplib's own default checks neither the certificate nor the name: anyone on the path could answer
        imap = imaplib.IMAP4_SSL(host, port, timeout=60, ssl_context=ssl.create_default_context())
    elif _loopback(host):
        imap = imaplib.IMAP4(host, port, timeout=60)
    else:
        raise ValueError("암호화 없는 접속은 이 컴퓨터 안의 테스트 서버에만 허용합니다.")
    imap.login(acct.get("login", acct["user"]), _password(acct))
    return imap


def special_folders(imap):
    """{role: server folder name} for the folders this app syncs."""
    out = {}
    for row in imap.list()[1]:
        m = isinstance(row, bytes) and re.match(rb'\((.*?)\) (?:"[^"]*"|NIL) (.+)', row)
        if not m:
            continue        # ponytail: a name sent as a literal is skipped; Gmail quotes its names
        name = m[2].decode().strip()
        if name.startswith('"'):
            name = re.sub(r"\\(.)", r"\1", name[1:-1])
        for flag in m[1].decode().split():
            if flag in ROLES:
                out[ROLES[flag]] = name
    return out


def list_name(row):
    """The folder name of one LIST row, as the server spells it (for commands), or None."""
    m = re.match(rb'\((.*?)\) (?:"[^"]*"|NIL) (.+)', row)
    if not m:
        return None
    name = m[2].decode().strip()
    return re.sub(r"\\(.)", r"\1", name[1:-1]) if name.startswith('"') else name


def _quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _set(uids):
    """Sorted UIDs as an IMAP set, runs folded: 1,2,3,7 -> 1:3,7."""
    parts, start, prev = [], None, None
    for u in list(uids) + [None]:
        if start is None:
            start = prev = u
        elif u is not None and u == prev + 1:
            prev = u
        else:
            parts.append(str(start) if start == prev else f"{start}:{prev}")
            start = prev = u
    return ",".join(parts)


def _ok(reply, what):
    if reply[0] != "OK":
        raise RuntimeError(f"{what} 실패")
    return reply[1]


def _batches(imap, uids):
    """Split UIDs into fetches bounded by count and by bytes (a FETCH is held in memory)."""
    sizes = {}
    for i in range(0, len(uids), 500):
        for item in _ok(imap.uid("FETCH", _set(uids[i:i + 500]), "(RFC822.SIZE)"), "크기 확인"):
            u = isinstance(item, bytes) and re.search(rb"\bUID (\d+)", item)
            s = u and re.search(rb"RFC822\.SIZE (\d+)", item)
            if s:
                sizes[int(u[1])] = int(s[1])
    batch, total = [], 0
    for u in uids:
        if u not in sizes:
            continue                            # gone since the search
        if batch and (len(batch) >= BATCH_MSGS or total + sizes[u] > BATCH_BYTES):
            yield batch
            batch, total = [], 0
        batch.append(u)
        total += sizes[u]
    if batch:
        yield batch


def _labels(text):
    m = re.search(r"X-GM-LABELS \(", text)
    out = []
    if m:
        for tok in re.finditer(r'"((?:[^"\\]|\\.)*)"|(\))|([^\s()"]+)', text[m.end():]):
            if tok[2]:
                break
            out.append(mutf7(re.sub(r"\\(.)", r"\1", tok[1]) if tok[1] is not None else tok[3]))
    return out


def _fetch(imap, uids, gm):
    items = "UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[]" + (" X-GM-MSGID X-GM-THRID X-GM-LABELS" if gm else "")
    recs, cur = [], None
    for item in _ok(imap.uid("FETCH", _set(uids), f"({items})"), "메일 받기"):
        head, lit = item if isinstance(item, tuple) else (item, None)
        if head is None:
            continue
        if re.match(rb"\d+ \(", head):          # a new message's answer starts here
            cur = {"meta": b"", "raw": None}
            recs.append(cur)
        if cur is None:
            continue
        cur["meta"] += head
        if lit is not None:
            if re.search(rb"BODY\[\] \{\d+\}$", head):
                cur["raw"] = lit
            else:                               # some other item sent as a literal (a label)
                cur["meta"] += b' "' + lit.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
    out = []
    for rec in recs:
        t = rec["meta"].decode("utf-8", "replace")
        g = lambda pat: (m := re.search(pat, t)) and m[1]
        if rec["raw"] is None or not g(r"\bUID (\d+)"):
            continue                            # an unasked flag update, not one of ours
        when = g(r'INTERNALDATE "([^"]+)"')
        try:
            when = datetime.datetime.strptime(when.strip(), "%d-%b-%Y %H:%M:%S %z") \
                .astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, AttributeError):
            pass
        out.append({"uid": int(g(r"\bUID (\d+)")), "flags": g(r"\bFLAGS \(([^)]*)\)") or "",
                    "internaldate": when, "size": len(rec["raw"]),
                    "gm_msgid": g(r"X-GM-MSGID (\d+)"), "gm_thrid": g(r"X-GM-THRID (\d+)"),
                    "labels": json.dumps(_labels(t), ensure_ascii=False), "raw": rec["raw"]})
    return out


COLS = ("uid", "gm_msgid", "gm_thrid", "labels", "flags", "internaldate", "size", *DERIVED, "raw")
INSERT = (f"INSERT OR IGNORE INTO message(account, folder, {', '.join(COLS)}) "
          f"VALUES(:account, :folder, {', '.join(':' + c for c in COLS)})")


def sync_folder(db, imap, account, role, name, days, gm):
    """Bring one folder up to date; returns how many mails were stored.

    First time: everything from the last `days` days. After that: UIDs above the last one
    seen. Each fetch commits as one transaction with its progress, so a kill at any point
    leaves whole batches only and the next run picks up the rest.
    """
    _ok(imap.select(_quote(name), readonly=True), f"{role} 열기")     # EXAMINE
    validity = int(imap.response("UIDVALIDITY")[1][0])
    uidnext = int(imap.response("UIDNEXT")[1][0])                     # read before the search
    row = db.execute("SELECT uidvalidity, last_uid, backfilled FROM folder WHERE account=? AND name=?",
                     (account, name)).fetchone()
    if row is None or row[0] != validity:
        # ponytail: a new UIDVALIDITY drops the folder's copy and fetches it again;
        # match by X-GM-MSGID instead if that ever costs too much.
        with db:
            db.execute("DELETE FROM message WHERE account=? AND folder=?", (account, name))
            db.execute("INSERT OR REPLACE INTO folder VALUES(?, ?, ?, ?, NULL, 0)", (account, name, role, validity))
        row = (validity, None, 0)
    _, last, done = row
    if done:
        found = _ok(imap.uid("SEARCH", "UID", f"{last + 1}:*"), "새 메일 찾기")
    else:
        d = datetime.date.today() - datetime.timedelta(days=days)
        found = _ok(imap.uid("SEARCH", "SINCE", f"{d.day}-{MONTHS[d.month - 1]}-{d.year}"), "메일 찾기")
    have = {u for (u,) in db.execute("SELECT uid FROM message WHERE account=? AND folder=?", (account, name))}
    floor = last if done else 0                 # "n:*" answers with the top mail even when it is below n
    todo = sorted({int(u) for u in (found[0] or b"").split()} - have)
    todo = [u for u in todo if u > floor]
    stored = 0
    for batch in _batches(imap, todo):
        msgs = _fetch(imap, batch, gm)
        with db:
            db.executemany(INSERT, [{"account": account, "folder": name, **m,
                                     **mailparse.derive(m["raw"], m["gm_thrid"], f"{account}/{name}/{m['uid']}")}
                                    for m in msgs])
            if done:
                db.execute("UPDATE folder SET last_uid=? WHERE account=? AND name=?", (batch[-1], account, name))
        stored += len(msgs)
    if not done:
        with db:
            db.execute("UPDATE folder SET backfilled=1, last_uid=? WHERE account=? AND name=?",
                       (uidnext - 1, account, name))
    refresh(db, imap, account, name, gm)
    return stored


DIRECT = "direct"        # mail handed to this host straight (never fetched): this host's copy is the only one


def take(db, raw, sent=False):
    """Store one mail that was handed to us, or (sent) our copy of one we sent from an address whose
    mail is kept here; False when we hold it already (the sender tried again).
    It gets a place of its own: account `direct`, folders `inbox` (all) and `trash`, kept here alone."""
    label = "\\Sent" if sent else "\\Inbox"
    with db:
        # first, so the write lock is ours before the next number is read
        db.executemany("INSERT OR IGNORE INTO folder VALUES(?, ?, ?, 0, NULL, 1)",
                       [(DIRECT, "inbox", "all"), (DIRECT, "trash", "trash")])
        uid = db.execute("SELECT coalesce(max(uid), 0) + 1 FROM message WHERE account=?", (DIRECT,)).fetchone()[0]
        d = mailparse.derive(raw, None, f"{DIRECT}/{uid}")
        old = d["message_id"] and db.execute("SELECT id, labels FROM message WHERE account=? AND message_id=?",
                                             (DIRECT, d["message_id"])).fetchone()
        if old:                                 # a mail to ourselves is one mail, sent and received (as in Gmail)
            have = json.loads(old[1] or "[]")
            if label not in have:
                db.execute("UPDATE message SET labels=?, flags=CASE WHEN ? THEN flags ELSE '' END WHERE id=?",
                           (json.dumps(have + [label]), sent, old[0]))
            return False
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute(INSERT, {"account": DIRECT, "folder": "inbox", "uid": uid, "gm_msgid": None, "gm_thrid": None,
                            "labels": json.dumps([label]), "flags": "\\Seen" if sent else "", "internaldate": now, "size": len(raw), **d, "raw": raw})
    return True


def _states(imap, uids, gm):
    """{uid: (flags, labels as JSON)} as the server has them now, for mails we already hold."""
    out = {}
    for i in range(0, len(uids), 500):
        metas = []
        for item in _ok(imap.uid("FETCH", _set(uids[i:i + 500]), "(UID FLAGS X-GM-LABELS)" if gm else "(UID FLAGS)"), "상태 확인"):
            head, lit = item if isinstance(item, tuple) else (item, None)
            if head is None:
                continue
            if re.match(rb"\d+ \(", head) or not metas:
                metas.append(b"")
            metas[-1] += head
            if lit is not None:                 # a label sent as a literal
                metas[-1] += b' "' + lit.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        for meta in metas:
            t = meta.decode("utf-8", "replace")
            u = re.search(r"\bUID (\d+)", t)
            f = re.search(r"\bFLAGS \(([^)]*)\)", t)
            if u and f:
                out[int(u[1])] = (f[1], json.dumps(_labels(t), ensure_ascii=False))
    return out


def refresh(db, imap, account, name, gm):
    """What changed on the server since we fetched: read marks, labels (archived, moved to the
    inbox), and mails no longer in this folder (deleted, or moved to the trash)."""
    held = sorted(u for (u,) in db.execute("SELECT uid FROM message WHERE account=? AND folder=?", (account, name)))
    if not held:
        return
    now = _states(imap, held, gm)
    if not now:
        return                                  # an empty answer about mail we hold: believe nothing, drop nothing
    # ponytail: every held mail is asked about each round (a few KB per thousand); use CONDSTORE's
    # CHANGEDSINCE when the folder is large enough for that to cost.
    with db:
        db.executemany("DELETE FROM message WHERE account=? AND folder=? AND uid=?",
                       [(account, name, u) for u in held if u not in now])
        db.executemany("UPDATE message SET flags=?, labels=? WHERE account=? AND folder=? AND uid=? "
                       "AND (flags IS NOT ? OR labels IS NOT ?)",
                       [(f, lb, account, name, u, f, lb) for u, (f, lb) in now.items()])


ACTS = {"star": ("+FLAGS", "(\\Flagged)"), "unstar": ("-FLAGS", "(\\Flagged)"),     # Gmail's star
        "read": ("+FLAGS", "(\\Seen)"), "unread": ("-FLAGS", "(\\Seen)"), "archive": ("-X-GM-LABELS", "(\\Inbox)"),
        "inbox": ("+X-GM-LABELS", "(\\Inbox)"), "trash": ("+X-GM-LABELS", "(\\Trash)")}


def act(acct, places, action, label=None, make=True):
    """Do one thing to mails on the server. `places` is {folder: [uid]}.
    trash is Gmail's own move to the trash (kept there 30 days); nothing here deletes for good.
    label / unlabel put one Gmail label on, or take it off; a label that is new is made first."""
    wire = label and _quote(to_mutf7(label))
    how = ACTS.get(action) or (("+" if action == "label" else "-") + "X-GM-LABELS", f"({wire})")
    imap = connect(acct)
    try:
        if action == "label" and make:           # one we already hold a mail under is there: a round trip saved
            try:
                imap.create(wire)                # NO when it is there already
            except imaplib.IMAP4.error:
                pass
        for folder, uids in places.items():
            _ok(imap.select(_quote(folder)), "폴더 열기")              # read-write
            _ok(imap.uid("STORE", _set(sorted(uids)), *how), "바꾸기")
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def sync_account(db, acct, days=90):
    imap = connect(acct)
    try:
        gm = "X-GM-EXT-1" in _ok(imap.capability(), "기능 확인")[0].decode().upper().split()
        found = special_folders(imap)
        if "all" not in found:
            raise RuntimeError("전체보관함이 IMAP에 보이지 않음 (Gmail 설정 > 라벨 > 'IMAP에 표시')")
        return {role: sync_folder(db, imap, acct["name"], role, name, days, gm) for role, name in found.items()}
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def header_counts(db, names=FORWARD_HEADERS):
    """How many stored mails carry each header — names and counts only."""
    counts, total = Counter(), 0
    parser = BytesParser(policy=policy.compat32)
    for (raw,) in db.execute("SELECT raw FROM message"):
        total += 1
        msg = parser.parsebytes(raw, headersonly=True)
        counts.update(n for n in names if n in msg)
    return total, {n: counts[n] for n in names}


def main(argv=None):
    ap = argparse.ArgumentParser(description="메일을 받아 이 컴퓨터의 DB에 저장한다 (서버는 읽기만).")
    ap.add_argument("--accounts", default="~/mail_app/accounts.json")
    ap.add_argument("--db", default="~/mail_app/data/mail.db")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--header-counts", action="store_true", help="받지 않고, 저장된 메일의 전달 헤더 수만 센다")
    a = ap.parse_args(argv)
    db = open_db(a.db)
    reindex(db)
    if a.header_counts:
        total, counts = header_counts(db)
        print(f"저장된 메일 {total}통")
        for name, n in counts.items():
            print(f"  {name}: {n}")
        return 0
    rc = 0
    for acct in json.loads(Path(a.accounts).expanduser().read_text()):
        if acct.get("send_only") or not acct.get("imap_host"):
            continue
        try:
            res = sync_account(db, acct, a.days)
            print(f"[{acct['name']}] " + ", ".join(f"{role} 새로 저장 {n}통" for role, n in res.items()))
        except Exception as e:
            rc = 1
            print(f"[{acct['name']}] 실패: {type(e).__name__}: {e}")
    for folder, n in db.execute("SELECT f.role, count(m.id) FROM folder f LEFT JOIN message m "
                                "ON m.account=f.account AND m.folder=f.name GROUP BY f.account, f.name"):
        print(f"  DB {folder}: {n}통")
    return rc


if __name__ == "__main__":
    sys.exit(main())
