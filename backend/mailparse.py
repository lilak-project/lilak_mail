"""Reading a stored mail: its headers, its text, its attachments, and its HTML made safe to show.

Everything here is derived from the raw message, so it can be made again (PV says which
version of these rules a stored row was derived with).
"""
import base64
import html
import re
import unicodedata
from email import policy
from email.header import decode_header
from email.parser import BytesParser
from email.utils import getaddresses
from html.parser import HTMLParser
from urllib.parse import urlsplit

PV = 1
_PARSER = BytesParser(policy=policy.compat32)          # the lenient one: odd mail must still open
_KOREAN = {"euc-kr", "euc_kr", "ks_c_5601-1987", "ks_c_5601", "ksc5601", "x-windows-949", "korean"}
RCPT_HEADERS = ("to", "cc", "delivered-to", "x-forwarded-to", "x-forwarded-for", "x-original-to")


def nfc(s):
    return unicodedata.normalize("NFC", s)


def decode(data, charset=None):
    """Bytes to text: the charset it says (EUC-KR read as its superset CP949), else UTF-8, else CP949."""
    cs = (charset or "").lower().strip()
    for c in ("cp949" if cs in _KOREAN else cs, "utf-8", "cp949"):
        try:
            if c:
                return data.decode(c)
        except (LookupError, UnicodeDecodeError):
            pass
    return data.decode("utf-8", "replace")


def words(value):
    """A header's value as text: raw 8-bit bytes and =?charset?…?= words both read."""
    value = str(value)
    if re.search(r"[\udc80-\udcff]", value):            # bytes the parser could not place
        value = decode(value.encode("ascii", "surrogateescape"))
    try:
        parts = decode_header(value)
    except Exception:
        parts = [(value, None)]
    out = []
    for data, cs in parts:
        if isinstance(data, bytes):
            if cs:
                data = decode(data, cs)
            else:
                try:
                    data = data.decode("raw-unicode-escape")
                except UnicodeDecodeError:
                    data = data.decode("latin-1")
        out.append(data)
    return nfc(re.sub(r"\s+", " ", "".join(out)).strip())


def parse(raw):
    return _PARSER.parsebytes(raw)


def _raw(msg, name):
    return [v for k, v in msg.raw_items() if k.lower() == name]


def header(msg, name):
    got = _raw(msg, name.lower())
    return words(got[0]) if got else ""


def addresses(msg, names):
    raws = [str(v) for n in names for v in _raw(msg, n)]
    return sorted({a.lower() for _, a in getaddresses(raws) if "@" in a})


def clean_name(name):
    """An attachment's name for saving: no path, no control characters, composed Hangul."""
    name = nfc(words(name or ""))
    name = re.sub(r"[\x00-\x1f\x7f/\\:]", "_", name).strip().lstrip(".")
    return name[:200] or "첨부"


def contents(msg):
    """(plain text or None, html or None, attachments). An attachment is
    {n, name, type, size, cid, data}; n is its place among the leaf parts."""
    text = htm = None
    files = []
    for n, part in enumerate(p for p in msg.walk() if not p.is_multipart()):
        ctype = part.get_content_type()
        data = part.get_payload(decode=True) or b""
        name = part.get_filename()
        body = part.get_content_disposition() != "attachment" and not name
        if body and ctype == "text/plain" and text is None:
            text = decode(data, part.get_content_charset())
        elif body and ctype == "text/html" and htm is None:
            htm = decode(data, part.get_content_charset())
        else:
            cid = (part.get("Content-ID") or "").strip().strip("<>")
            files.append({"n": n, "name": clean_name(name), "type": ctype, "size": len(data), "cid": cid, "data": data})
    return text, htm, files


# ── HTML ────────────────────────────────────────────────────────────────────────────────
# Three layers, each enough against a tracker on its own for what it covers: only the tags
# and attributes below survive; the page carries a CSP that lets nothing load; and the
# screen shows it in a sandboxed frame that runs no script.
_TAGS = set("a abbr b bdi bdo big blockquote br caption center cite code col colgroup dd del dfn div dl dt em "
            "font h1 h2 h3 h4 h5 h6 hr i img ins kbd li mark ol p pre q s samp small span strike strong style sub "
            "sup table tbody td tfoot th thead tr tt u ul var wbr".split())
_VOID = {"br", "col", "hr", "img", "wbr", "embed", "frame"}    # no end tag follows these
_DROP = {"script", "title", "noscript", "iframe", "frame", "frameset", "object", "embed", "applet", "svg", "math",
         "template", "textarea", "select", "button", "audio", "video", "canvas", "form"}
_ATTRS = set("align alt bgcolor border cellpadding cellspacing class color colspan dir face height lang rowspan "
             "size style valign width".split())
_TINY = re.compile(r"(^ [01](px)?\||\|[01](px)?\||\b(width|height)\s*:\s*[01](px)?\s*(;|!|$)|display\s*:\s*none|visibility\s*:\s*hidden)", re.I)
_HOST = re.compile(r"(?<![@\w.-])((?:[a-z0-9-]+\.)+[a-z]{2,})(?![\w-])", re.I)


class _Clean(HTMLParser):
    def __init__(self, images, cids):
        super().__init__(convert_charrefs=True)
        self.images, self.cids = images, cids
        self.out, self.text = [], []
        self.skip = 0                   # inside a dropped element
        self.style = False
        self.blocked = 0
        self.link = None                # [host, shown text] while inside <a href>

    def handle_starttag(self, tag, attrs):
        if tag in _DROP:
            self.skip += tag not in _VOID
            return
        if self.skip or tag not in _TAGS:
            return
        keep = {k: v or "" for k, v in attrs if k in _ATTRS}
        attrs = dict(attrs)
        if tag == "a":
            href = (attrs.get("href") or "").strip()
            if urlsplit(href).scheme.lower() in ("http", "https", "mailto"):
                keep.update(href=href, title=href, target="_blank", rel="noopener noreferrer")
                self.link = [(urlsplit(href).hostname or "").lower(), []]
        elif tag == "img":
            src = (attrs.get("src") or "").strip()
            low = src.lower()
            # A 1-pixel or hidden picture only tells the sender the mail was opened: never loaded,
            # and not counted, so "show images" is offered only where there is something to see.
            if _TINY.search(f' {attrs.get("width") or ""}|{attrs.get("height") or ""}|{attrs.get("style") or ""}'):
                return
            if low.startswith("cid:") and src[4:] in self.cids:
                keep["src"] = self.cids[src[4:]]
            elif re.match(r"data:image/(png|jpe?g|gif|webp);", low):
                keep["src"] = src
            elif low.startswith("https://"):   # the only kind "show images" can bring: counted when held back
                if self.images:
                    keep["src"] = src
                else:
                    self.blocked += 1
            if "src" not in keep:
                return                  # nothing to show: no broken-picture mark in its place
        elif tag == "style":
            self.style = True
        self.out.append("<" + tag + "".join(f' {k}="{html.escape(v)}"' for k, v in keep.items()) + ">")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in _DROP and tag not in _VOID:
            self.skip -= 1
        if tag == "style":
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in _DROP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in _TAGS or tag in _VOID:
            return
        if tag == "style":
            self.style = False
        if tag == "a" and self.link:
            host, shown = self.link
            self.link = None
            said = _HOST.search("".join(shown))
            said = said and said[1].lower().removeprefix("www.")
            real = host.removeprefix("www.")
            # the words name one site and the link goes to another: say where it really goes
            if said and real and said != real and not real.endswith("." + said):
                self.out.append(f'</a> <span style="color:#b91c1c;font-size:12px">[실제 주소: {html.escape(host)}]</span>')
                return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.skip:
            return
        if self.style:
            self.out.append(data.replace("</", "<\\/"))
            return
        if self.link:
            self.link[1].append(data)
        self.text.append(data)
        self.out.append(html.escape(data, quote=False))


def clean_html(source, images=False, files=()):
    """(a whole page safe to put in a sandboxed frame, its text, how many images were held back)."""
    cids = {f["cid"]: f"data:{f['type']};base64,{base64.b64encode(f['data']).decode()}"
            for f in files if f["cid"] and re.fullmatch(r"image/(png|jpe?g|gif|webp)", f["type"])
            and f["size"] <= 2 << 20}
    p = _Clean(images, cids)
    try:
        p.feed(source)
        p.close()
    except Exception:                   # a page the parser gives up on is shown as its text so far
        pass
    csp = "default-src 'none'; style-src 'unsafe-inline'; img-src data:" + (" https:" if images else "")
    page = ('<!doctype html><html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
            '<base target="_blank"><style>body{font:14px/1.55 system-ui,sans-serif;margin:12px;'
            'word-break:break-word;color:#1e293b;background:#fff}img{max-width:100%;height:auto}</style></head><body>'
            + "".join(p.out) + "</body></html>")
    return page, nfc(re.sub(r"[ \t\r\f\v]+", " ", "".join(p.text))).strip(), p.blocked


def derive(raw, gm_thrid=None, key=""):
    """The columns made from a raw message. `key` stands in for a missing Message-ID."""
    msg = parse(raw)
    text, htm, files = contents(msg)
    if text is None and htm is not None:
        text = clean_html(htm)[1]
    mid = header(msg, "Message-ID")
    refs = re.findall(r"<[^<>\s]+>", header(msg, "References"))
    reply = re.findall(r"<[^<>\s]+>", header(msg, "In-Reply-To"))
    sender = addresses(msg, ("from",))
    return {
        "message_id": mid, "in_reply_to": " ".join(reply), "refs": " ".join(refs),
        "subject": header(msg, "Subject"), "sender": header(msg, "From"),
        "recipients": header(msg, "To"), "cc": header(msg, "Cc"), "date": header(msg, "Date"),
        "from_addr": sender[0] if sender else "", "rcpt": " ".join(addresses(msg, RCPT_HEADERS)),
        "body_text": nfc(text or "")[:200_000],
        "has_attach": int(any(not f["cid"] or not f["type"].startswith("image/") for f in files)),
        # Gmail's own thread where there is one; else the first mail the chain names.
        # ponytail: a reply whose References lost the root starts a thread of its own.
        "thread": gm_thrid or (refs or reply or [mid or key])[0],
        "pv": PV,
    }
