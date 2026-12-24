"""A small IMAP server for tests: Gmail-like folders and FETCH items, and a log of every command.

It behaves like a real server where it matters for the checks: a body fetched without
PEEK in a folder opened with SELECT sets \\Seen, and "n:*" answers with the top mail
even when its UID is below n.
"""
import datetime
import re
import socketserver
from types import SimpleNamespace
import time


def _in_set(spec, uids):
    top, out = max(uids, default=0), set()
    for part in spec.split(","):
        a, _, b = part.partition(":")
        a = top if a == "*" else int(a)
        b = a if not b else (top if b == "*" else int(b))
        out |= {u for u in uids if min(a, b) <= u <= max(a, b)}
    return out


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        s = self.server

        def send(*lines):
            self.wfile.write(b"".join(line.encode() + b"\r\n" for line in lines))

        send("* OK fake IMAP ready")
        box, rw = None, False
        for line in self.rfile:
            tag, _, rest = line.decode().rstrip("\r\n").partition(" ")
            cmd, _, args = rest.partition(" ")
            cmd = cmd.upper()
            if cmd == "UID":
                sub, _, args = args.partition(" ")
                cmd = "UID " + sub.upper()
            s.log.append((cmd, args))
            if cmd == "CAPABILITY":
                send("* CAPABILITY IMAP4rev1 SPECIAL-USE X-GM-EXT-1", f"{tag} OK done")
            elif cmd == "LOGIN":
                ok = [a.strip('"') for a in args.split(" ")] == [s.user, s.password]
                send(f"{tag} OK in" if ok else f"{tag} NO bad login")
            elif cmd == "LIST":
                send(*[f'* LIST (\\HasNoChildren {f["flags"]}) "/" "{n}"' for n, f in s.folders.items()],
                     f"{tag} OK done")
            elif cmd in ("EXAMINE", "SELECT"):
                box = s.folders.get(args.strip('"'))
                if box is None:
                    send(f"{tag} NO no such folder")
                    continue
                rw = cmd == "SELECT"
                nxt = max([m.uid for m in box["msgs"]], default=0) + 1
                send(f"* {len(box['msgs'])} EXISTS", f"* OK [UIDVALIDITY {box['uidvalidity']}] ok",
                     f"* OK [UIDNEXT {nxt}] ok", f"{tag} OK [{'READ-WRITE' if rw else 'READ-ONLY'}] done")
            elif cmd == "UID SEARCH":
                key, _, val = args.partition(" ")
                if key == "SINCE":
                    d = datetime.datetime.strptime(val, "%d-%b-%Y").date()
                    hit = [m.uid for m in box["msgs"] if m.date.date() >= d]
                else:
                    hit = sorted(_in_set(val, [m.uid for m in box["msgs"]]))
                send("* SEARCH " + " ".join(map(str, hit)), f"{tag} OK done")
            elif cmd == "UID FETCH":
                spec, _, items = args.partition(" ")
                want = _in_set(spec, [m.uid for m in box["msgs"]])
                body = "BODY" in items
                if body:
                    time.sleep(s.fetch_delay)
                for i, m in enumerate(box["msgs"], 1):
                    if m.uid not in want:
                        continue
                    if not body:
                        send(f"* {i} FETCH (UID {m.uid} RFC822.SIZE {len(m.raw)} FLAGS ({' '.join(sorted(m.flags))}) "
                             f"X-GM-LABELS ({' '.join(m.labels)}))")
                        continue
                    if rw and "PEEK" not in items:
                        m.flags.add("\\Seen")
                    # FLAGS comes after the body on purpose: the client must not expect an order
                    self.wfile.write(
                        (f"* {i} FETCH (X-GM-THRID {m.thrid} X-GM-MSGID {m.msgid} X-GM-LABELS ({' '.join(m.labels)}) "
                         f'UID {m.uid} RFC822.SIZE {len(m.raw)} INTERNALDATE "{m.date:%d-%b-%Y %H:%M:%S} +0000" '
                         f"BODY[] {{{len(m.raw)}}}\r\n").encode() + m.raw
                        + f" FLAGS ({' '.join(sorted(m.flags))}))\r\n".encode())
                send(f"{tag} OK done")
            elif cmd == "UID STORE":            # UID STORE set +FLAGS|-FLAGS|+X-GM-LABELS|-X-GM-LABELS (x)
                spec, how, what = args.split(" ", 2)
                if not rw:
                    send(f"{tag} NO read-only")
                    continue
                vals = what.strip("()").split()
                for m in [m for m in box["msgs"] if m.uid in _in_set(spec, [x.uid for x in box["msgs"]])]:
                    if how.endswith("FLAGS") and "LABELS" not in how:
                        m.flags = (m.flags | set(vals)) if how[0] == "+" else (m.flags - set(vals))
                    elif "\\Trash" in vals and how[0] == "+":      # Gmail moves it to the trash
                        box["msgs"].remove(m)
                        bin_ = next(f for f in s.folders.values() if "\\Trash" in f["flags"])
                        m.uid = max([x.uid for x in bin_["msgs"]], default=0) + 1
                        bin_["msgs"].append(m)
                    else:
                        quoted = ['"' + v.strip('"').replace("\\", "\\\\") + '"' for v in vals]
                        m.labels = [x for x in m.labels if x not in quoted] + (quoted if how[0] == "+" else [])
                send(f"{tag} OK stored")
            elif cmd == "APPEND":               # APPEND "folder" (flags) "date" {n}  then the bytes
                m = re.match(r'"((?:[^"\\]|\\.)*)" \(([^)]*)\) "[^"]*" \{(\d+)\}$', args)
                to = m and s.folders.get(m[1])
                if not to:
                    send(f"{tag} NO no such folder")
                    continue
                send("+ go")
                raw = self.rfile.read(int(m[3]))
                self.rfile.readline()
                uid = max([x.uid for x in to["msgs"]], default=0) + 1
                to["msgs"].append(SimpleNamespace(uid=uid, raw=raw, labels=['"\\\\Sent"'], flags=set(m[2].split()),
                                                  date=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
                                                  msgid=5000 + uid, thrid=5000 + uid))
                send(f"{tag} OK appended")
            elif cmd == "LOGOUT":
                send("* BYE", f"{tag} OK bye")
                return
            else:
                send(f"{tag} BAD unknown")


class FakeIMAP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, folders, user="tester", password="test-only", fetch_delay=0.0):
        self.folders, self.user, self.password, self.fetch_delay = folders, user, password, fetch_delay
        self.log = []
        super().__init__(("127.0.0.1", 0), Handler)

    def handle_error(self, request, client_address):
        pass                                    # a killed client just goes away
