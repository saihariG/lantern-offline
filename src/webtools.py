"""Read public HTTPS pages only after the caller has approved a URL or search."""
import html.parser
import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit


class Blocked(Exception):
    pass


def _parts(url):
    if len(url) > 4096 or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise Blocked("Use a valid HTTPS URL without spaces.")
    p = urlsplit(url)
    host = p.hostname or ""
    if (p.scheme != "https" or p.netloc.lower() not in (host, host + ":443")
            or len(host) > 253 or not re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith((".local", ".localhost", ".internal", ".home", ".arpa",
                              ".lan", ".corp", ".localdomain", ".onion", ".test", ".invalid"))):
        raise Blocked("Only public HTTPS domain names on port 443 without credentials are allowed.")
    return p


def _addresses(host):
    # Absolute name avoids resolver search suffixes. Reject mixed private/public answers.
    answers = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM,
                                 proto=socket.IPPROTO_TCP)
    for family, _, _, _, addr in answers:
        ip = ipaddress.ip_address(addr[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or
                (family == socket.AF_INET6 and (addr[3] or ip.sixtofour or ip.teredo
                 or ip not in ipaddress.ip_network("2000::/3")))):
            raise Blocked("Non-public or special-purpose address refused.")
    return answers


class _LimitedStream(io.RawIOBase):
    """Cap all HTTP bytes including chunk metadata and headers."""
    def __init__(self, sock):
        self.sock, self.left = sock, 1024 * 1024

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.left <= 0:
            raise Blocked("Page exceeds the download limit.")
        n = self.sock.recv_into(buffer, min(len(buffer), self.left))
        self.left -= n
        return n


def _download(url):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
    p = _parts(url)
    for _ in range(4):
        host = p.hostname
        target = quote(p.path or "/", safe="/%:;=@&+$,!*'()~-")
        if p.query:
            target += "?" + quote(p.query, safe="/?%:;=@&+$,!*'()~-")
        for family, kind, proto, _, addr in _addresses(host)[:3]:
            with socket.socket(family, kind, proto) as raw:
                raw.settimeout(3)
                try:
                    raw.connect(addr)  # Pinned numeric address. No proxies or second lookup.
                except OSError:
                    continue
                with ctx.wrap_socket(raw, server_hostname=host) as tls:
                    tls.sendall((f"GET {target} HTTP/1.1\r\nHost: {host}\r\n"
                                 "User-Agent: Lantern/1.0 (personal Mac web reader)\r\n"
                                 "Accept-Encoding: identity\r\nConnection: close\r\n\r\n").encode("ascii"))
                    with http.client.HTTPResponse(_LimitedStream(tls)) as r:
                        r.begin()
                        if r.status in (301, 302, 303, 307, 308):
                            dest = r.getheader("Location", "")
                            if not dest or re.search(r"[\s\x00-\x1f\x7f\\]", dest):
                                raise Blocked("Invalid redirect.")
                            p = _parts(urljoin(p.geturl(), dest))
                            if p.hostname != host:
                                raise Blocked("Redirect to another host requires separate approval.")
                            break
                        if r.status != 200:
                            raise Blocked(f"HTTP {r.status}.")
                        mime = r.headers.get_content_type()
                        if (mime not in ("text/plain", "text/markdown", "text/html",
                                         "application/xhtml+xml", "application/json") or
                                r.getheader("Content-Encoding", "identity").lower() != "identity"):
                            raise Blocked("This reader supports uncompressed text and HTML only.")
                        enc = r.headers.get_content_charset()
                        if enc not in ("utf-8", "iso-8859-1", "windows-1252"):
                            enc = "utf-8"
                        return p.geturl(), mime, r.read(768 * 1024).decode(enc, "replace")
        else:
            raise Blocked("Could not connect to the site.")
    raise Blocked("Too many redirects.")


def _clean(text):
    return " ".join(text.split())


class _Page(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = self.capture = None
        self.title, self.body, self.links = [], [], []
        self.start = self.priority = 0

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag in ("script", "style", "noscript", "svg", "template", "nav", "footer",
                   "iframe", "aside", "select"):
            self.skip = tag
        elif tag == "title":
            self.capture = self.title
        elif tag == "a" and "result__a" in classes:
            self.capture = []
            self.links.append((attrs.get("href") or "", self.capture))
        priority = int(tag == "main" or attrs.get("role") == "main")
        if tag == "article":
            priority = 2
        if "mw-parser-output" in classes:
            priority = 3
        if priority > self.priority:
            self.priority, self.start = priority, len(self.body)

    def handle_endtag(self, tag):
        if self.skip == tag:
            self.skip = None
        elif tag in ("title", "a"):
            self.capture = None

    def handle_data(self, text):
        if not self.skip:
            (self.capture if self.capture is not None else self.body).append(text)


def _extract(kind, arg):
    if kind == "wiki":
        _, _, body = _download("https://en.wikipedia.org/w/api.php?" + urlencode(
            dict(action="opensearch", search=arg, namespace=0, limit=5, format="json")))
        _, names, _, urls = json.loads(body)
        links = zip(urls, names)
    else:
        url = arg if kind == "read" else "https://html.duckduckgo.com/html/?" + urlencode({"q": arg})
        final, mime, body = _download(url)
        page = _Page()
        if mime in ("text/html", "application/xhtml+xml"):
            page.feed(body)
            page.close()
            body = " ".join(page.body[page.start:])
            if len(body) < 100:
                body = " ".join(page.body)
        if kind == "read":
            text = _clean(body)
            if not text:
                raise Blocked("No readable text. This site may need JavaScript.")
            title = _clean(" ".join(page.title))[:200] or urlsplit(final).hostname
            return f"{title}\n{final}\n{text}"[:6000]
        links = ((href, " ".join(parts)) for href, parts in page.links)
    results = []
    for href, name in links:
        try:
            link = parse_qs(urlsplit(href).query).get("uddg", [href])[0] if kind == "ddg" else href
            _parts(link)
            if name and len(link) <= 900:
                results.append(f"{_clean(name)[:220]}\n{link}")
            if len(results) == 5:
                break
        except (Blocked, ValueError):
            continue
    if not results:
        raise Blocked("No readable results.")
    return ("Wikipedia" if kind == "wiki" else "DuckDuckGo") + "\n" + "\n\n".join(results)


def _run(kind, arg):
    # The deadline includes DNS resolution, trickled responses, and parsing.
    try:
        proc = subprocess.run([sys.executable, "-ISB", __file__], env={},
                              input=json.dumps([kind, arg]).encode(), capture_output=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise Blocked("Request timed out.") from None
    except OSError:
        raise Blocked("Unable to start the web reader.") from None
    if proc.returncode:
        raise Blocked(proc.stdout.decode().strip() or "Reader failed.")
    return proc.stdout.decode().strip()


def read_url(url: str) -> str:
    try:
        _parts(url)
        return _run("read", url)
    except (Blocked, ValueError) as exc:
        return f"Web read failed: {exc}"


def search(query: str) -> str:
    query = _clean(query)
    if not 1 <= len(query) <= 300:
        return "Web search failed: use 1 to 300 characters."
    for kind in ("ddg", "wiki"):
        try:
            return _run(kind, query)
        except Blocked:
            pass
    return "Web search failed. DuckDuckGo and Wikipedia were unavailable, blocked, or returned no results."


if __name__ == "__main__":
    try:
        output = _extract(*json.load(sys.stdin))
    except Blocked as exc:
        print(exc)
        sys.exit(1)
    except ssl.SSLCertVerificationError:
        print("Could not verify the site's TLS certificate.")
        sys.exit(1)
    except socket.gaierror:
        print("Could not resolve the domain. Check your internet connection.")
        sys.exit(1)
    except Exception:
        print("The site was unreachable or its response was unreadable.")
        sys.exit(1)
    sys.stdout.buffer.write(output.encode("utf-8"))
