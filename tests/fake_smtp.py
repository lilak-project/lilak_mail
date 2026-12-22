"""A tiny SMTP server for the tests: AUTH PLAIN, MAIL, RCPT, DATA. Remembers what it was handed.
`refuse` holds recipients it says no to; `drop` makes it hang up in the middle of DATA."""
import base64
import socketserver


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        s = self.server
        say = lambda line: self.wfile.write(line.encode() + b"\r\n")   # noqa: E731
        say("220 fake SMTP")
        sender, rcpt = None, []
        for line in self.rfile:
            cmd = line.decode().rstrip("\r\n")
            up = cmd.upper()
            if up.startswith("EHLO"):
                self.wfile.write(b"250-fake\r\n250 AUTH PLAIN\r\n")
            elif up.startswith("AUTH PLAIN"):
                got = base64.b64decode(cmd.split(" ", 2)[2]).split(b"\0")
                ok = [g.decode() for g in got[1:]] == [s.user, s.password]
                s.logins += 1
                say("235 ok" if ok else "535 bad login")
            elif up.startswith("MAIL FROM:"):
                sender, rcpt = cmd[10:].split(">")[0].strip("<> "), []
                say("250 ok")
            elif up.startswith("RCPT TO:"):
                a = cmd[8:].strip("<> ")
                if a in s.refuse:
                    say("550 no such user")
                else:
                    rcpt.append(a)
                    say("250 ok")
            elif up == "DATA":
                say("354 go")
                data = b""
                for more in self.rfile:
                    if s.drop:
                        return                  # hang up with the mail half taken
                    if more == b".\r\n":
                        break
                    data += more[1:] if more.startswith(b"..") else more
                s.mails.append((sender, rcpt, data))
                say("250 taken")
            elif up == "RSET":
                say("250 ok")
            elif up == "QUIT":
                say("221 bye")
                return
            else:
                say("502 unknown")


class FakeSMTP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, user="tester", password="test-only"):
        self.user, self.password = user, password
        self.mails, self.refuse, self.drop, self.logins = [], set(), False, 0
        super().__init__(("127.0.0.1", 0), Handler)
