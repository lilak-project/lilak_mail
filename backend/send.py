"""Sending (stage 3): build a message, hand it to the address's own SMTP server.

Each address logs in to its own server (accounts.json: smtp_host, smtp_port, smtp_mode).
A send-only account (a work address that only forwards) keeps no Sent folder we can read, so a copy is APPENDed to the
first IMAP account's Sent folder; Gmail's SMTP files its own copy.
Nothing here is retried: a mail is handed over once, and what happened is recorded.
"""
import imaplib
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, formatdate, getaddresses, make_msgid

import mailparse
import sync

MAX_BYTES = 24 << 20            # under both servers' limits (34 MB and 49 MB) once base64 has grown it
MAX_RCPT = 50
_ADDR = re.compile(r"[^@\s<>\"(),;:\\]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


class Refused(Exception):
    """The server said no, or we could not log in: certainly not sent."""


class Unknown(Exception):
    """The line broke after the mail was handed over: it may or may not have gone."""


def addrs(text):
    """'A <a@x>, b@y' -> [(name, addr)]. ValueError names the piece that is not an address."""
    text = text or ""
    if re.search(r"[\r\n\x00]", text):
        raise ValueError("주소에 줄바꿈이 있습니다.")
    out = []
    for name, addr in getaddresses([text.replace(";", ",")]):
        if not (name or addr):
            continue
        if not _ADDR.fullmatch(addr):
            raise ValueError(f"주소가 아닙니다: {(addr or name)[:60]}")
        out.append((re.sub(r"\s+", " ", name).strip(), addr))
    return out


def build(sender, to, cc, bcc, subject, text, files=(), reply=None, htm=""):
    """(raw bytes, envelope recipients, raw with a Bcc line for our own Sent copy).
    `sender` is (name, addr); `files` are {name, type, data}; `reply` is the parsed mail answered."""
    rcpt = list(dict.fromkeys(a for _, a in [*to, *cc, *bcc]))
    if not rcpt:
        raise ValueError("받는 사람이 없습니다.")
    if len(rcpt) > MAX_RCPT:
        raise ValueError(f"받는 사람은 {MAX_RCPT}명까지입니다.")
    msg = EmailMessage(policy=SMTP)
    msg["From"] = formataddr(sender)
    if to:
        msg["To"] = ", ".join(formataddr(a) for a in to)
    if cc:
        msg["Cc"] = ", ".join(formataddr(a) for a in cc)
    msg["Subject"] = re.sub(r"[\r\n\x00]+", " ", subject or "").strip()   # a header is one line
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender[1].rsplit("@", 1)[1])
    if reply is not None:
        mid = mailparse.header(reply, "Message-ID").strip()
        refs = re.findall(r"<[^<>\s]+>", mailparse.header(reply, "References"))
        if mid:
            msg["In-Reply-To"] = mid
            msg["References"] = " ".join([*refs[-20:], mid])
    msg.set_content(text or "", charset="utf-8", cte="base64")
    if htm:                                     # written with sizes or bold: both ways, the plain one first
        msg.add_alternative(f'<div style="white-space:pre-wrap">{htm}</div>', subtype="html", charset="utf-8", cte="base64")
    for f in files:
        main, _, sub = (f.get("type") or "").partition("/")
        if not re.fullmatch(r"[\w.+-]+", main) or not re.fullmatch(r"[\w.+-]+", sub):
            main, sub = "application", "octet-stream"
        if main in ("text", "message", "multipart"):   # sent as plain bytes, never re-read as text
            main, sub = "application", "octet-stream"
        msg.add_attachment(f["data"], maintype=main, subtype=sub, filename=mailparse.clean_name(f.get("name")))
    raw = msg.as_bytes()
    if len(raw) > MAX_BYTES:
        raise ValueError(f"메일이 너무 큽니다 ({len(raw) >> 20} MB, 한도 {MAX_BYTES >> 20} MB).")
    kept = raw
    if bcc:                                     # only our own copy remembers who was hidden
        kept = b"Bcc: " + ", ".join(a for _, a in bcc).encode() + b"\r\n" + raw
    return raw, rcpt, kept


def _smtp(acct):
    host, port, mode = acct["smtp_host"], int(acct.get("smtp_port") or 587), acct.get("smtp_mode", "starttls")
    if mode == "ssl":
        return smtplib.SMTP_SSL(host, port, timeout=60, context=ssl.create_default_context())
    s = smtplib.SMTP(host, port, timeout=60)
    if mode == "starttls":
        s.starttls(context=ssl.create_default_context())
    elif not sync._loopback(host):
        s.close()
        raise ValueError("암호화 없는 접속은 이 컴퓨터 안의 테스트 서버에만 허용합니다.")
    return s


def deliver(acct, raw, rcpt):
    """Hand `raw` to the account's server. Refused = certainly not sent; Unknown = cannot tell."""
    handed = False
    try:
        s = _smtp(acct)
        s.login(acct.get("login", acct["user"]), sync._password(acct))
    except Exception as e:                      # nothing was handed over yet
        raise Refused(type(e).__name__) from None
    try:
        # step by step, not sendmail(): that sends to whoever was accepted when only some were refused.
        # Here one refusal stops the whole mail, so "sent" always means "to everyone named".
        s.ehlo_or_helo_if_needed()
        code, _ = s.mail(acct["user"])
        if code != 250:
            raise Refused(f"SMTPSenderRefused {code}")
        for r in rcpt:
            code, _ = s.rcpt(r)
            if code not in (250, 251):
                s.rset()
                raise Refused("SMTPRecipientsRefused")
        handed = True
        code, _ = s.data(raw)
        if code != 250:
            raise Refused(f"SMTPDataError {code}")
    except Refused:
        raise
    except smtplib.SMTPResponseException as e:
        raise Refused(f"{type(e).__name__} {e.smtp_code}") from None
    except Exception as e:                      # the line broke: before DATA nothing went, after it we cannot tell
        raise (Unknown if handed else Refused)(type(e).__name__) from None
    finally:
        try:
            s.quit()
        except Exception:
            pass


def keep_copy(acct, raw):
    """Put our copy in the IMAP account's Sent folder, read."""
    imap = sync.connect(acct)
    try:
        name = next((sync.list_name(row) for row in imap.list()[1] if isinstance(row, bytes) and b"\\Sent" in row), None)
        if not name:
            raise RuntimeError("NoSentFolder")
        typ, _ = imap.append(sync._quote(name), "(\\Seen)", imaplib.Time2Internaldate(time.time()), raw)
        if typ != "OK":
            raise RuntimeError("AppendRefused")
    finally:
        try:
            imap.logout()
        except Exception:
            pass
