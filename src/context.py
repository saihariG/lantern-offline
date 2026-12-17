"""Small, read-only project search. All content stays in memory."""
import collections
import importlib.util
import math
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path


_SKIP = set("""
node_modules bower_components __pycache__ site-packages dist-packages venv
target build dist vendor pods deriveddata coverage out caches cache
library keychains wallets secrets credentials keys ssh backups trash
""".split())
_PRIVATE = re.compile(
    r"(?:^|[-_. ])(?:env|id_(?:rsa|dsa|ecdsa|ed25519)|secret[s]?|passwords?|passwd|"
    r"credentials?|tokens?|private|keychains?|cookies?|session[s]?|wallets?|"
    r"auth|oauth|keys?|netrc|shadow|history|login[s]?)(?:[-_. ]|$)|"
    r"(?:apikey|accesskey|privatekey|clientsecret|accesstoken|refreshtoken|"
    r"service[-_ ]?account|client[-_ ]?secret|kubeconfig|recovery[-_ ]?phrase|"
    r"seed[-_ ]?phrase)|\.(?:p12|pfx|pem|key|jks|kdbx?|keychain-db|ovpn)(?:\.|$)"
)
_SUFFIXES = set("""
txt text md mdx markdown rst org adoc tex csv tsv json jsonl xml html htm
css scss sass less yaml yml toml ini cfg conf py pyi ipynb js jsx cjs mjs
ts tsx vue svelte c h cc cpp cxx hpp cs m mm go rs rb java kt kts swift
scala lua sh zsh bash fish ps1 php pl r jl dart sql graphql proto gradle
ex exs erl hrl clj hs zig tf dockerfile make cmake diff patch pdf
""".split())
_NAMES = set("readme changelog license makefile dockerfile gemfile procfile notes todo".split())
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_HIDDEN = getattr(stat, "UF_HIDDEN", 0) | (0x40000000 if sys.platform == "darwin" else 0)
_CAP = 512_000
_CACHE = 5_000_000
_LINE_SECRET = re.compile(
    r"(?i)(?:(?:\b|_)(?:pass(?:word|wd|phrase)|pwd|secret|(?:api|private|access)[-_ ]?key|"
    r"(?:access[-_ ]?|refresh[-_ ]?|auth[-_ ]?)?token|authorization|cookie|"
    r"database_url|(?:seed|recovery)[-_ ]?phrase)(?:_\w{1,32})?[\"']?\s*[:=]|"
    r"\b(?:bearer\s+[\w.-]{8,}|sk-[\w-]{15,}|gh[opusr]_[\w-]{12,}|github_pat_|"
    r"AKIA[A-Z0-9]{16}|AIza[\w-]{20,}|xox[baprs]-|eyJ[\w-]{10,}\.eyJ)|"
    r"://[^/\s:@]{1,128}:[^/\s]{1,256}@|-----BEGIN [^\n]{0,48}PRIVATE KEY-----)"
)


def allowed(name: str) -> bool:
    """Check one component only. Opening files still requires no-follow checks."""
    if not isinstance(name, str) or not name or len(name) > 255:
        return False
    n = unicodedata.normalize("NFKC", name).casefold()
    return (n == n.strip() and n.isprintable() and not n.startswith((".", "~"))
            and not any(ch in n for ch in "/\\:") and n not in _SKIP
            and not n.endswith((".app", ".bundle", ".framework", ".photoslibrary",
                                ".xcarchive", ".min.js", ".min.css", ".lock"))
            and not _PRIVATE.search(n))


def _parts(path):
    if not isinstance(path, str) or len(path) > 800 or path.startswith("/"):
        raise ValueError("Use a short project-relative path.")
    parts = tuple(x for x in path.split("/") if x not in ("", "."))
    if len(parts) > 16 or not all(map(allowed, parts)):
        raise ValueError("Hidden, private and out-of-project paths are excluded.")
    return parts


def _supported(name):
    name = name.casefold()
    return name in _NAMES or name.rpartition(".")[2] in _SUFFIXES


def _clean(text):
    if "PRIVATE KEY-----" in text or "\0" in text:
        return ""
    if _LINE_SECRET.search(text):
        text = "\n".join("[redacted]" if _LINE_SECRET.search(line) else line
                         for line in text.splitlines())
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", " ", text)


def _stamp(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _regular(st):
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
            and not getattr(st, "st_flags", 0) & _HIDDEN)


def _pdf(fd, seconds):
    """Keep the parser out of the inference process. Pass an open fd, never a path."""
    module = importlib.util.find_spec("pypdf")
    if not module or not module.origin:
        raise ValueError("PDF support is unavailable.")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", os.path.abspath(__file__), str(fd),
             str(Path(module.origin).resolve().parent.parent)],
            pass_fds=(fd,), cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=min(5., seconds), check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError("PDF locked, invalid or over the extraction limits.") from None
    return tuple(_clean(p) for p in result.stdout.decode("utf8", "replace").split("\0"))


def _pdf_worker():
    import resource
    import signal
    def check_memory(*_):
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if rss > (384 * 1024**2 if sys.platform == "darwin" else 384 * 1024):
            os._exit(2)
    sys.path.insert(0, sys.argv[2])
    from pypdf import PdfReader
    signal.signal(signal.SIGALRM, check_memory)
    signal.setitimer(signal.ITIMER_REAL, .1, .1)
    try:
        with os.fdopen(int(sys.argv[1]), "rb") as f:
            reader = PdfReader(f)
            left = _CAP
            for i, page in enumerate(reader.pages):
                if i >= 120 or left <= 0:
                    break
                try:
                    text = (page.extract_text() or "")[:min(left, 40_000)]
                except Exception:
                    text = ""
                left -= len(text)
                sys.stdout.buffer.write((b"\0" if i else b"") + text.replace("\0", " ").encode("utf8", "replace"))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


_STOP = set("""
a about an and are as at be been by can could did do does during file files find for
from give have help how i if in into is it its list local me my of on or our
please project reference references say says search should show tell that the these this
to up use using was we what when where which who why will with would you your
""".split())
_WORD = re.compile(r"[^\W_]+")


def _terms(text):
    return _WORD.findall(text.casefold())


def _variants(term):
    # Apply weaker matches only after exact terms, never remove exact identifiers.
    if term in ("fridge", "fridges"):
        return {"refrigerator", "refrigerators"}
    if len(term) < 4 or not term.isalpha():
        return set()
    if term.endswith("ies"):
        return {term[:-3]+"y"}
    if term.endswith("y"):
        return {term[:-1]+"ies"}
    return {term[:-1] if term.endswith("s") else term+"s"}


def _windows(page):
    """Overlapping windows with original character offsets for citations."""
    start = 0
    while start < len(page):
        end = min(start + 730, len(page))
        if end < len(page):
            boundary = max(page.rfind("\n", start+530, end), page.rfind(" ", start+530, end))
            if boundary > start:
                end = boundary
        yield start, page[start:end]
        if end == len(page):
            return
        start = end - 165
        next_gap = re.search(r"\s+", page[start:start+40])
        if next_gap:
            start += next_gap.end()


class Project:
    def __init__(self, root: Path):
        root = Path(root)
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Choose a real project directory.")
        self.root = root.resolve(strict=True)
        st = self.root.stat()
        self._identity = st.st_dev, st.st_ino
        self._cache = collections.OrderedDict()
        self._used = 0
        self._lock = threading.Lock()

    @contextmanager
    def _directory(self, parts):
        fd = os.open(self.root, _DIR)
        try:
            if _stamp(os.fstat(fd))[:2] != self._identity:
                raise ValueError("Project moved. Select the folder again.")
            for part in parts:
                child = os.open(part, _DIR, dir_fd=fd)
                os.close(fd)
                fd = child
                st = os.fstat(fd)
                if st.st_dev != self._identity[0] or getattr(st, "st_flags", 0) & _HIDDEN:
                    raise ValueError("Hidden, offline-only or mounted folder excluded.")
            yield fd
        finally:
            os.close(fd)

    def _walk(self, base, deadline, depth):
        queue = collections.deque([base])
        seen = 0
        directories = 0
        while queue and directories < 100 and seen < 2200 and time.monotonic() < deadline:
            parts = queue.popleft()
            directories += 1
            entries = []
            try:
                with self._directory(parts) as fd, os.scandir(fd) as files:
                    for entry in files:
                        seen += 1
                        if seen > 2200 or time.monotonic() >= deadline:
                            break
                        if not allowed(entry.name):
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if st.st_dev != self._identity[0] or getattr(st, "st_flags", 0) & _HIDDEN:
                            continue
                        folder = stat.S_ISDIR(st.st_mode)
                        if folder or (_regular(st) and _supported(entry.name)):
                            entries.append((folder, entry.name, st))
            except (OSError, ValueError):
                if parts == base:
                    raise
                continue
            for folder, name, st in sorted(entries, key=lambda x: (not x[0], x[1].casefold())):
                next_parts = parts + (name,)
                if len(next_parts) > 16 or len("/".join(next_parts)) > 800:
                    continue
                if folder and len(next_parts) - len(base) < depth:
                    queue.append(next_parts)
                yield next_parts, folder, st

    def listing(self, path: str = ".") -> str:
        rows = []
        length = 0
        try:
            for parts, folder, _ in self._walk(_parts(path), time.monotonic()+1., 3):
                line = "/".join(parts) + ("/" if folder else "")
                length += len(line) + 1
                if length > 3600 or len(rows) >= 110:
                    rows.append("… Narrow the folder to see more.")
                    break
                rows.append(line)
        except (OSError, ValueError):
            return "Folder unavailable or outside the allowed project paths."
        return "\n".join(rows) or "No eligible local files or folders."

    def _load(self, parts, deadline):
        if not parts or not _supported(parts[-1]):
            raise ValueError("Choose a supported text, source code or PDF file.")
        pdf = parts[-1].lower().endswith(".pdf")
        with self._directory(parts[:-1]) as directory:
            st = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            if not _regular(st) or st.st_dev != self._identity[0]:
                raise ValueError("Links, special and unavailable files are excluded.")
            if st.st_size > (16*1024**2 if pdf else _CAP):
                raise ValueError("File too large for local context.")
            with self._lock:
                cached = self._cache.get(parts)
                if cached and cached[0] == _stamp(st):
                    self._cache.move_to_end(parts)
                    return cached[1]
            fd = os.open(parts[-1], _FILE, dir_fd=directory)
            with os.fdopen(fd, "rb") as f:
                if _stamp(os.fstat(fd)) != _stamp(st):
                    raise ValueError("File changed. Retry.")
                if pdf:
                    pages = _pdf(fd, max(.05, deadline-time.monotonic()))
                else:
                    data = f.read(_CAP)
                    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                    pages = (_clean(text),)
                if _stamp(os.fstat(fd)) != _stamp(st):
                    raise ValueError("File changed. Retry.")
        size = sum(map(len, pages))
        with self._lock:
            old = self._cache.pop(parts, None)
            self._used += size - (old[2] if old else 0)
            self._cache[parts] = (_stamp(st), pages, size)
            while self._used > _CACHE or len(self._cache) > 600:
                self._used -= self._cache.popitem(last=False)[1][2]
        return pages

    def read(self, path: str, offset: int = 0) -> str:
        try:
            parts = _parts(path)
            offset = max(0, int(offset))
            pages = self._load(parts, time.monotonic()+5.)
        except (OSError, ValueError, TypeError, OverflowError):
            return "File unavailable, unsupported, too large or outside the allowed project paths."
        if not any(p.strip() for p in pages):
            return "No readable text. Scanned PDFs require OCR."
        pdf = path.lower().endswith(".pdf")
        text = "\n".join(f"[page {i}]\n{p}" for i, p in enumerate(pages, 1)) if pdf else pages[0]
        if offset >= len(text):
            return "End of available text."
        header = f"[{'/'.join(parts)} • offset {offset}]\n"
        if pdf and offset:
            header += f"[page {text.count('[page ', 0, offset) or 1}]\n"
        end = offset + 4940 - len(header)
        tail = f"\n[Continue at offset {end}]" if len(text) > end else ""
        return header + text[offset:end] + tail

    def search(self, query: str) -> str:
        query = str(query or "")[:480]
        words = _terms(query)
        terms = list(dict.fromkeys(x for x in words if x not in _STOP and len(x) > 1))[:16]
        if not terms:
            return "Enter specific local keywords or a filename."
        phrase = " ".join(words)
        alternatives = {term: _variants(term) for term in terms}
        pairs = set(zip(terms, terms[1:]))
        candidates = []
        counts = collections.Counter()
        chunks = total = 0
        last = time.monotonic() + 7.
        limited = False
        try:
            paths = [(parts, st) for parts, folder, st in self._walk((), time.monotonic()+1., 9) if not folder]
        except (OSError, ValueError):
            return "Project folder unavailable."
        def priority(item):
            name = " ".join(_terms("/".join(item[0])))
            return -sum(w in name for w in terms), len(item[0]), item[1].st_size
        for index, (parts, st) in enumerate(sorted(paths, key=priority)):
            if index >= 500 or time.monotonic() >= last or total >= _CACHE:
                limited = True
                break
            try:
                pages = self._load(parts, last)
            except (OSError, ValueError):
                continue
            name = "/".join(parts)
            title = set(_terms(parts[-1]))
            title_hits = title.intersection(terms)
            total += sum(map(len, pages))
            pdf = name.lower().endswith(".pdf")
            for page_no, page in enumerate(pages, 1):
                for pos, snippet in _windows(page):
                    chunks += 1
                    tokens = _terms(snippet)
                    bag = set(tokens)
                    exact = bag.intersection(terms)
                    found = exact.union(w for w in terms if not bag.isdisjoint(alternatives[w]))
                    if not found and not (title_hits and page_no == 1 and not pos):
                        continue
                    hit = len(words) > 1 and " "+phrase+" " in " "+" ".join(tokens)+" "
                    adjacent = len(pairs.intersection(zip(tokens, tokens[1:]))) if pairs else 0
                    counts.update(found)
                    candidates.append((name, page_no if pdf else 0, pos, snippet,
                                       found, title_hits, hit, adjacent, len(exact)))
        def score(row):
            found, title_hits, hit, adjacent, exact_count = row[4:]
            weight = sum(1 + math.log((chunks+1)/(counts[w]+1)) for w in found)
            return (weight * (1 + .35*len(found)) + 3*len(title_hits)
                    + 12*hit + 3*adjacent + 2*exact_count)
        rows = []
        length = 0
        selected = []
        for row in sorted(candidates, key=score, reverse=True):
            name, page_no, pos, snippet = row[:4]
            if any(name == n and page_no == p and abs(pos-o) < 730 for n,p,o in selected):
                continue
            location = f"p. {page_no}" if page_no else f"offset {pos}"
            entry = f"[{name} • {location}]\n" + (re.sub(r"\s+", " ", snippet) if page_no else snippet).strip()
            if length + len(entry) + 2 > 3930:
                continue
            rows.append(entry)
            length += len(entry) + 2
            selected.append((name, page_no, pos))
            if len(rows) == 6:
                break
        text = "\n\n".join(rows) or "No matching excerpts in the local files searched."
        return text + ("\n[Partial search. Narrow the project or query.]" if limited else "")


if __name__ == "__main__":
    _pdf_worker()
