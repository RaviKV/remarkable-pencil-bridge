#!/usr/bin/env python3
"""Pencil Bridge: write on reMarkable notebooks from an iPad browser.

Usage:  python bridge.py [--host 127.0.0.1] [--port 8095]
Needs:  the rmscene package, and rmapi (https://github.com/ddvk/rmapi) already logged in.

Settings (environment variables):
  BRIDGE_LABEL  word that marks notebooks this app may change (default: iPad)
  BRIDGE_DATA   folder for the PIN and backups (default: next to this file)
  RMAPI_BIN     path to rmapi (default: rmapi)

Safety rules:
  * Only notebooks whose name ends in " (iPad)", or your own label, can be changed.
  * Every save first keeps the old notebook in the backups folder.
  * Saving only ADDS strokes. A page that cannot be rewritten byte for byte is refused.
  * Home network only: traffic is plain HTTP, protected by the PIN in pin.txt.
"""
import argparse, hmac, html, io, json, logging, os, re, secrets, subprocess, tempfile
import threading, time, uuid, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rmscene import CrdtId, LwwValue, read_blocks, scene_items as si, write_blocks
from rmscene.crdt_sequence import CrdtSequenceItem
from rmscene.scene_stream import (AuthorIdsBlock, MigrationInfoBlock, PageInfoBlock, RootTextBlock,
                                  SceneGroupItemBlock, SceneLineItemBlock, SceneTreeBlock,
                                  TreeNodeBlock)

HERE = Path(__file__).resolve().parent
RMAPI = os.environ.get("RMAPI_BIN", "rmapi")
DATA = Path(os.environ.get("BRIDGE_DATA", HERE))
BACKUPS, PIN_FILE = DATA / "backups", DATA / "pin.txt"
LABEL = os.environ.get("BRIDGE_LABEL", "iPad").strip()
SUFFIX, KEEP_BACKUPS, MAX_BODY = f" ({LABEL})", 100, 20_000_000
AUTHOR = uuid.UUID("5d0c2f0e-7a53-4c1b-9b1e-3f6a2f8e4d71")  # marks ink made by this bridge
ROOT, END = CrdtId(0, 1), CrdtId(0, 0)
COLORS = {"black": si.PenColor.BLACK, "blue": si.PenColor.BLUE, "red": si.PenColor.RED}
CSS = {0: "#111", 1: "#888", 2: "#fff", 3: "#f5d90a", 4: "#3a9d4a", 5: "#e65fa5", 6: "#1f5fd0",
       7: "#d0312d", 8: "#888", 9: "#f5d90a", 10: "#3a9d4a", 11: "#1aa7b8", 12: "#b83fb0", 13: "#f5d90a"}
log = logging.getLogger("bridge")
cloud = threading.Lock()   # one rmapi job at a time
done_saves = set()         # save ids already uploaded, so a retry cannot add ink twice
sessions, bad_pins = set(), []


class Oops(Exception):
    """A problem to show to the user."""


# ---------- reMarkable cloud ----------
def rmapi(*args, cwd=None):
    try:
        r = subprocess.run([RMAPI, "-ni", *args], cwd=cwd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        raise Oops("The reMarkable cloud took too long to answer.")
    if r.returncode:
        log.error("rmapi %s failed: %s", args[0], (r.stderr or r.stdout)[-400:])
        raise Oops(f"The reMarkable cloud step '{args[0]}' failed.")
    return r.stdout


def listing():
    raw = rmapi("-json", "find", "/")
    nodes = json.loads(raw)
    by_id = {n["id"]: n for n in nodes}
    out = []
    for n in nodes:
        if n["type"] != "DocumentType":
            continue
        parts, parent, ok = [n["name"]], n["parent"], True
        while parent:
            up = by_id.get(parent)
            if not up:
                ok = False   # in the trash, or an unknown folder
                break
            parts.insert(0, up["name"])
            parent = up["parent"]
        # names with "/" confuse rmapi paths, and hidden/dash names look like options
        if ok and not any("/" in p or p.startswith((".", "-")) for p in parts):
            out.append({"id": n["id"], "name": n["name"], "path": "/" + "/".join(parts),
                        "modified": n["modifiedClient"], "editable": editable(n["name"])})
    return sorted(out, key=lambda d: d["modified"], reverse=True)


def editable(name):
    return name.endswith(SUFFIX)


def find_doc(doc_id):
    docs = listing()
    doc = next((d for d in docs if d["id"] == doc_id), None)
    if not doc:
        raise Oops("I can't find that notebook any more.")
    if sum(d["path"] == doc["path"] for d in docs) > 1:
        raise Oops("Two notebooks share this name and folder. Rename one on the tablet first.")
    return doc, docs


def download(doc):
    with tempfile.TemporaryDirectory() as tmp:
        rmapi("get", doc["path"], cwd=tmp)
        files = list(Path(tmp).glob("*.rmdoc"))
        if len(files) != 1:
            raise Oops("The notebook did not download properly.")
        with zipfile.ZipFile(files[0]) as z:
            return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def upload(files, name, folder, replace):
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / f"{name}.rmdoc"
        f.write_bytes(make_zip(files))
        try:
            rmapi("put", *(["--force"] if replace else []), str(f), folder)
        except Oops:
            if not replace:
                raise
            log.warning("replace failed, trying once more")
            rmapi("put", "--force", str(f), folder)


def backup(doc, files):
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    safe = re.sub(r"[^\w ()-]", "_", doc["name"])
    f = BACKUPS / f"{time.strftime('%Y-%m-%d_%H%M%S')}_{safe}.rmdoc"
    f.write_bytes(make_zip(files))
    os.chmod(f, 0o600)
    for old in sorted(BACKUPS.glob("*.rmdoc"))[:-KEEP_BACKUPS]:
        old.unlink()
    return f


# ---------- notebook files ----------
def content(files):
    name = next((n for n in files if n.endswith(".content") and "/" not in n), None)
    if not name:
        raise Oops("This file has no notebook inside.")
    return name[: -len(".content")], json.loads(files[name])


def page_ids(c):
    if c.get("cPages"):
        return [p["id"] for p in c["cPages"]["pages"] if not p.get("deleted", {}).get("value")]
    return list(c.get("pages") or [])


def need_notebook(c):
    if c.get("fileType") not in ("notebook", ""):
        raise Oops("This is a PDF or ebook. Only handwritten notebooks work so far.")


def css(line):
    if line.color_rgba:
        r, g, b, _ = line.color_rgba
        return f"rgb({r},{g},{b})"
    return CSS.get(int(line.color), "#111")


def draw_info(raw):
    strokes, text = [], False
    for b in read_blocks(io.BytesIO(raw)):
        text = text or isinstance(b, RootTextBlock)
        if isinstance(b, SceneLineItemBlock) and b.item.value and b.item.value.points:
            line = b.item.value
            if line.tool in (si.Pen.ERASER, si.Pen.ERASER_AREA):
                continue
            wide = si.Pen.is_highlighter(line.tool) or line.tool == si.Pen.SHADER
            widths = sorted(p.width for p in line.points)
            strokes.append({"c": css(line), "a": 0.4 if wide else 1,
                            "w": max(1, widths[len(widths) // 2] / 4),
                            "p": [round(v, 1) for p in line.points for v in (p.x, p.y)]})
    return strokes, text


def open_doc(files):
    doc_id, c = content(files)
    need_notebook(c)
    pages = []
    for pid in page_ids(c):
        raw = files.get(f"{doc_id}/{pid}.rm")
        strokes, text = draw_info(raw) if raw else ([], False)
        pages.append({"id": pid, "strokes": strokes, "text": text})
    return {"width": c.get("customZoomPageWidth") or 1404,
            "height": c.get("customZoomPageHeight") or 1872, "pages": pages}


def clean_strokes(data):
    out = []
    if not isinstance(data, list) or not 0 < len(data) <= 5000:
        raise Oops("There is nothing to save.")
    for s in data:
        color, width, pts = COLORS[s["color"]], float(s["width"]), s["points"]
        if not 0.5 <= width <= 20 or not 0 < len(pts) <= 20000:
            raise Oops("A stroke looks wrong, so nothing was saved.")
        points = []
        for x, y, pressure in pts:
            x, y, pressure = float(x), float(y), float(pressure)
            if not (abs(x) <= 5000 and -100 <= y <= 50000 and 0 <= pressure <= 1):
                raise Oops("A stroke is off the page, so nothing was saved.")
            points.append(si.Point(x, y, 0, 0, round(width * 4), round(pressure * 255)))
        if len(points) == 1:   # a dot needs two points to be visible
            p = points[0]
            points.append(si.Point(p.x + 0.5, p.y + 0.5, 0, 0, p.width, p.pressure))
        out.append(si.Line(color, si.Pen.FINELINER_2, points, width / 2, 0.0))
    return out


def blank_page():
    """An empty page with one layer."""
    layer = CrdtId(0, 11)
    buf = io.BytesIO()
    write_blocks(buf, [
        AuthorIdsBlock(author_uuids={1: uuid.uuid4()}),
        MigrationInfoBlock(migration_id=CrdtId(1, 1), is_device=True),
        PageInfoBlock(loads_count=1, merges_count=0, text_chars_count=0, text_lines_count=0),
        SceneTreeBlock(tree_id=layer, node_id=END, is_update=True, parent_id=ROOT),
        TreeNodeBlock(si.Group(node_id=ROOT)),
        TreeNodeBlock(si.Group(node_id=layer, label=LwwValue(CrdtId(0, 12), "Layer 1"))),
        SceneGroupItemBlock(ROOT, CrdtSequenceItem(CrdtId(0, 13), END, END, 0, layer))])
    return buf.getvalue()


def add_ink(raw, lines):
    """Return the page with extra strokes on its top layer. Nothing else changes."""
    blocks = list(read_blocks(io.BytesIO(raw)))
    check = io.BytesIO()
    write_blocks(check, blocks)
    if check.getvalue() != raw:
        raise Oops("This page uses a format I can't rewrite safely, so I left it alone.")
    authors = next((b for b in blocks if isinstance(b, AuthorIdsBlock)), None)
    layers = [b.item.value for b in blocks if isinstance(b, SceneGroupItemBlock)
              and b.parent_id == ROOT and b.item.value]
    if not authors or not layers:
        raise Oops("I can't find a layer to write on, so I left the page alone.")
    author = next((k for k, v in authors.author_uuids.items() if v == AUTHOR), None)
    if author is None:
        author = max(authors.author_uuids, default=0) + 1
        authors.author_uuids[author] = AUTHOR
    layer = layers[-1]
    siblings = [b.item for b in blocks if isinstance(b, SceneLineItemBlock) and b.parent_id == layer]
    nxt = max([int(n) for b in blocks for n in re.findall(r"CrdtId\(\d+, (\d+)\)", str(b))], default=20) + 1
    used_as_left = {i.left_id for i in siblings}
    tail = [i.item_id for i in siblings if i.item_id not in used_as_left]
    left = tail[-1] if tail else END
    for n, line in enumerate(lines, start=nxt):
        item = CrdtId(author, n)
        blocks.append(SceneLineItemBlock(layer, CrdtSequenceItem(item, left, END, 0, line)))
        left = item
    out = io.BytesIO()
    write_blocks(out, blocks)
    before, after = len(draw_info(raw)[0]), len(draw_info(out.getvalue())[0])
    if after != before + len(lines):
        raise Oops("The new page failed its check, so nothing was saved.")
    return out.getvalue()


def copy_files(files):
    """Same notebook under a new document id."""
    old, c = content(files)
    need_notebook(c)
    new = str(uuid.uuid4())
    return {n.replace(old, new, 1) if n.startswith(old) else n: d for n, d in files.items()}


# ---------- actions ----------
def do_open(q):
    doc, _ = find_doc(q["id"])
    return {**doc, **open_doc(download(doc))}


def do_copy(q):
    doc, docs = find_doc(q["id"])
    folder, name = doc["path"].rsplit("/", 1)[0] or "/", doc["name"] + SUFFIX
    target = folder.rstrip("/") + "/" + name
    if any(d["path"] == target for d in docs):
        raise Oops(f'"{name}" already exists. Open that one instead.')
    upload(copy_files(download(doc)), name, folder, replace=False)
    made = next((d for d in listing() if d["path"] == target), None)
    if not made:
        raise Oops("The copy did not show up in the cloud.")
    return made


def do_save(q):
    lines, save_id = clean_strokes(q["strokes"]), str(q["save_id"])
    doc, _ = find_doc(q["id"])
    if not editable(doc["name"]):
        raise Oops(f'This is an original. Make a "{LABEL}" copy first.')
    files = download(doc)     # always start from the newest version
    if save_id not in done_saves:
        doc_id, c = content(files)
        need_notebook(c)
        if doc_id != doc["id"] or q["page"] not in page_ids(c):
            raise Oops("That page is no longer in the notebook.")
        kept = backup(doc, files)
        name = f"{doc_id}/{q['page']}.rm"
        raw = files.get(name)
        if raw is None:
            raw = blank_page()
        files[name] = add_ink(raw, lines)
        try:
            upload(files, doc["name"], doc["path"].rsplit("/", 1)[0] or "/", replace=True)
        except Oops:
            raise Oops(f"The upload failed. Your notebook is safe in backups/{kept.name}")
        done_saves.add(save_id)
        log.info("saved %d strokes", len(lines))
    return {**doc, **open_doc(files)}


ACTIONS = {"/api/list": lambda q: listing(), "/api/open": do_open, "/api/copy": do_copy, "/api/save": do_save}


# ---------- web server ----------
class Web(BaseHTTPRequestHandler):
    server_version, sys_version = "PencilBridge", ""
    timeout = 60

    def send(self, code, body, kind="application/json", headers=()):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"), *headers):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        log.info("%s %s", self.client_address[0], fmt % args)

    def do_GET(self):
        if self.path == "/":
            page = (HERE / "page.html").read_text(encoding="utf-8").replace("__LABEL__", html.escape(LABEL))
            return self.send(200, page.encode(), "text/html; charset=utf-8")
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if self.headers.get("Content-Type") != "application/json" or not 0 < size <= MAX_BODY:
                return self.send(400, {"error": "Bad request"})
            q = json.loads(self.rfile.read(size))
            if self.path == "/api/login":
                return self.login(q)
            m = re.search(r"(?:^|;\s*)bridge=([\w-]+)", self.headers.get("Cookie", ""))
            if not m or m[1] not in sessions:
                return self.send(401, {"error": "Please enter the PIN."})
            if self.path not in ACTIONS:
                return self.send(404, {"error": "Not found"})
            with cloud:
                result = ACTIONS[self.path](q)
            self.send(200, result)
        except Oops as e:
            self.send(409, {"error": str(e)})
        except (KeyError, TypeError, ValueError):
            log.exception("bad request")
            self.send(400, {"error": "Something in that request was not right. Nothing was saved."})
        except Exception:
            log.exception("unexpected")
            self.send(500, {"error": "Something broke in the bridge. Check its log."})

    def login(self, q):
        now = time.time()
        bad_pins[:] = [t for t in bad_pins if now - t < 600]
        if len(bad_pins) >= 10:
            return self.send(429, {"error": "Too many tries. Wait 10 minutes."})
        if not hmac.compare_digest(str(q.get("pin", "")).encode(), PIN_FILE.read_text().strip().encode()):
            bad_pins.append(now)
            return self.send(401, {"error": "Wrong PIN."})
        token = secrets.token_urlsafe(32)
        sessions.add(token)
        cookie = f"bridge={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
        self.send(200, {"ok": True}, headers=[("Set-Cookie", cookie)])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8095)
    a = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,29}", LABEL):
        ap.error("BRIDGE_LABEL can only use letters, numbers, spaces, - and _ (30 at most)")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("rmscene").setLevel(logging.ERROR)
    if not PIN_FILE.exists():
        fd = os.open(PIN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"{secrets.randbelow(10**8):08d}\n")
    log.info("Pencil Bridge on http://%s:%d (PIN is in %s)", a.host, a.port, PIN_FILE)
    ThreadingHTTPServer((a.host, a.port), Web).serve_forever()


if __name__ == "__main__":
    main()
