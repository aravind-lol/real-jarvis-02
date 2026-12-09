"""Spidey's picture board: a small window beside the floating bot that shows a picture.

Pictures come from Wikipedia (free, no key, no account): the lead image of the best-matching article. Only the search
words leave the laptop, the image is only ever downloaded from upload.wikimedia.org, and it is decoded and re-saved as
a plain PNG here (size-capped) before spidey sees it. Nothing is written to disk: the last few pictures live in memory.

Drawings (a short list of plain shapes: polygons, lines, ovals, rectangles, short text) are checked by validate_drawing
before the board draws them, so a bad or hostile event can only ever become a few coloured shapes inside the board,
never a window, a link or a button.
"""
from __future__ import annotations

import io
import re
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote, urlparse

W, H = 400, 300                    # the drawing area, in drawing units (spidey scales it)
MAX_SHAPES = 220
MAX_NUMS = 600                     # numbers in one shape (300 points)
MAX_TOTAL = 16000                  # numbers in a whole drawing
MAX_TEXT, MAX_TITLE = 40, 60
MAX_BYTES = 6_000_000              # a downloaded picture
MAX_FILE = 40_000_000              # a picture file of yours
MAX_PIXELS = 50_000_000            # refuse to decode anything bigger (decompression bombs)
OUT_W, OUT_H = 900, 700            # pictures are shrunk to fit this before spidey gets them
IMAGE_HOSTS = {"upload.wikimedia.org", "thumb.wikimedia.org"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
WIKI_API = "https://en.wikipedia.org/w/api.php"
# Wikimedia refuses agents without a link in them (403); this is one person's assistant, one picture at a time
USER_AGENT = "JARVIS-Zero/1.0 (https://localhost/; personal desktop assistant, single user)"
KINDS = {"poly", "oval", "rect", "text"}
_HEX = re.compile(r"^#[0-9a-f]{6}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f ­​-‏‪-‮⁦-⁩]")

NAMED = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00",
    "orange": "#ffa500", "purple": "#800080", "pink": "#ffc0cb", "brown": "#a52a2a", "gray": "#808080", "grey": "#808080",
    "silver": "#c0c0c0", "gold": "#ffd700", "navy": "#000080", "teal": "#008080", "maroon": "#800000", "olive": "#808000",
    "lime": "#00ff00", "aqua": "#00ffff", "cyan": "#00ffff", "magenta": "#ff00ff", "fuchsia": "#ff00ff",
    "skyblue": "#87ceeb", "lightblue": "#add8e6", "darkblue": "#00008b", "lightgreen": "#90ee90",
    "darkgreen": "#006400", "forestgreen": "#228b22", "lightgray": "#d3d3d3", "lightgrey": "#d3d3d3",
    "darkgray": "#a9a9a9", "darkgrey": "#a9a9a9", "beige": "#f5f5dc", "tan": "#d2b48c", "khaki": "#f0e68c",
    "salmon": "#fa8072", "coral": "#ff7f50", "tomato": "#ff6347", "crimson": "#dc143c", "violet": "#ee82ee",
    "indigo": "#4b0082", "turquoise": "#40e0d0", "chocolate": "#d2691e", "sienna": "#a0522d", "wheat": "#f5deb3",
    "ivory": "#fffff0", "snow": "#fffafa", "lavender": "#e6e6fa", "peru": "#cd853f", "saddlebrown": "#8b4513",
    "darkorange": "#ff8c00", "steelblue": "#4682b4", "royalblue": "#4169e1", "dodgerblue": "#1e90ff",
    "deepskyblue": "#00bfff", "seagreen": "#2e8b57", "limegreen": "#32cd32", "yellowgreen": "#9acd32",
    "darkred": "#8b0000", "firebrick": "#b22222", "hotpink": "#ff69b4", "slategray": "#708090", "dimgray": "#696969",
}


class PictureError(Exception):
    pass


# ---------------- checking (both ends) ----------------

def clean_text(text, n: int = MAX_TEXT) -> str:
    """Plain text only: control and invisible characters removed, spaces squeezed, at most n characters."""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", str(text or ""))).strip()[:n]


def colour(v) -> str | None:
    """'#rrggbb', '' for none/transparent, or None when it isn't a colour we know."""
    s = str(v or "").strip().lower()
    if s in ("none", "transparent"):
        return ""
    if s in NAMED:
        return NAMED[s]
    if re.fullmatch(r"#[0-9a-f]{3}", s):
        return "#" + "".join(ch * 2 for ch in s[1:])
    if re.fullmatch(r"#[0-9a-f]{6}", s):
        return s
    m = re.fullmatch(r"rgba?\(\s*([\d.]+%?)\s*,\s*([\d.]+%?)\s*,\s*([\d.]+%?)(?:\s*,\s*[\d.]+%?)?\s*\)", s)
    if m:
        vals = []
        for g in m.groups():
            x = float(g[:-1]) * 2.55 if g.endswith("%") else float(g)
            vals.append(max(0, min(255, round(x))))
        return "#%02x%02x%02x" % tuple(vals)
    return None


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > 1e6:
        return None
    return float(v)


def validate_drawing(d) -> dict | None:
    """{'title', 'bg', 'shapes'} with every shape checked and every number clamped near the drawing area, or None.
    A shape is {'k': 'poly'|'oval'|'rect'|'text', 'p': [numbers], 'fill': '#rrggbb'|'', 'line': '#rrggbb'|'', 'w': width}
    plus 'closed' (poly) or 'text', 'size', 'a' (text: start/middle/end)."""
    if not isinstance(d, dict) or not isinstance(d.get("shapes"), list):
        return None
    out, total = [], 0
    for s in d["shapes"][:MAX_SHAPES]:
        if not isinstance(s, dict) or s.get("k") not in KINDS or not isinstance(s.get("p"), list):
            continue
        k = s["k"]
        nums = [_num(v) for v in s["p"][:MAX_NUMS + 1]]
        if None in nums or len(nums) > MAX_NUMS:
            continue
        if (k == "poly" and (len(nums) < 4 or len(nums) % 2)) or (k in ("oval", "rect") and len(nums) != 4) or \
                (k == "text" and len(nums) != 2):
            continue
        total += len(nums)
        if total > MAX_TOTAL:
            break
        p = [round(max(-40.0, min((W if i % 2 == 0 else H) + 40.0, v)), 1) for i, v in enumerate(nums)]
        fill = s.get("fill", "")
        line = s.get("line", "")
        fill = fill if isinstance(fill, str) and (fill == "" or _HEX.match(fill)) else ""
        line = line if isinstance(line, str) and (line == "" or _HEX.match(line)) else ""
        if k == "text":
            text = clean_text(s.get("text"))
            if not text or not fill:
                continue
            size = _num(s.get("size")) or 14.0
            anchor = s.get("a") if s.get("a") in ("start", "middle", "end") else "start"
            out.append({"k": "text", "p": p, "text": text, "size": round(max(6.0, min(48.0, size)), 1), "fill": fill,
                        "a": anchor})
            continue
        w = _num(s.get("w"))
        w = round(max(0.0, min(16.0, 1.0 if w is None else w)), 2)
        if not fill and not (line and w > 0):
            continue                                  # invisible
        shape = {"k": k, "p": p, "fill": fill, "line": line, "w": w}
        if k == "poly":
            shape["closed"] = bool(s.get("closed"))
        out.append(shape)
    if not out:
        return None
    bg = d.get("bg")
    return {"title": clean_text(d.get("title"), MAX_TITLE),
            "bg": bg if isinstance(bg, str) and _HEX.match(bg) else "#ffffff", "shapes": out}


# ---------------- SVG → shapes ----------------




# ---------------- pictures ----------------

def allowed_image_url(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return u.scheme == "https" and (u.hostname or "") in IMAGE_HOSTS and not u.username and u.port in (None, 443)


def to_png(data: bytes, max_w: int = OUT_W, max_h: int = OUT_H) -> bytes:
    """Any picture → a plain PNG no bigger than max_w x max_h (first frame of an animation, turned upright)."""
    from PIL import Image, ImageOps
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > MAX_PIXELS:
            raise PictureError("too big")
        im.seek(0)
        im = ImageOps.exif_transpose(im)
        im.thumbnail((max_w, max_h))
        im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
        out = io.BytesIO()
        im.save(out, "PNG", optimize=False)
        return out.getvalue()
    except PictureError:
        raise
    except Exception as exc:
        raise PictureError("not a picture") from exc


def local_png(path) -> bytes:
    """One of your own picture files as a PNG for the board (never changes the file)."""
    p = Path(path)
    if p.suffix.lower() not in IMAGE_EXT or not p.is_file():
        raise PictureError("not a picture file")
    if p.stat().st_size > MAX_FILE:
        raise PictureError("too big")
    return to_png(p.read_bytes())


class Pictures:
    """The lead picture of the best-matching Wikipedia article. Only the search words are sent."""

    def __init__(self, client=None):
        import httpx
        self.client = client or httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0),
                                             headers={"User-Agent": USER_AGENT}, follow_redirects=False)

    def find(self, query: str) -> dict | None:
        """{'title', 'img', 'page', 'desc'} or None when nothing with a picture matches."""
        q = re.sub(r"\s+", " ", str(query or "")).strip()[:200]
        if not q:
            return None
        params = {"action": "query", "format": "json", "formatversion": "2", "generator": "search", "gsrsearch": q,
                  "gsrlimit": "6", "gsrnamespace": "0", "prop": "pageimages|description|pageprops",
                  "piprop": "thumbnail", "pithumbsize": "800", "ppprop": "disambiguation", "redirects": "1"}
        r = self.client.get(WIKI_API, params=params)
        r.raise_for_status()
        pages = sorted((r.json().get("query") or {}).get("pages") or [], key=lambda p: p.get("index", 99))
        # an article named exactly what was asked for beats a better-ranked one ("red panda" → Red panda, not a zoo star)
        pages.sort(key=lambda p: str(p.get("title", "")).lower() != q.lower())
        for p in pages:
            if "disambiguation" in (p.get("pageprops") or {}):
                continue
            img = (p.get("thumbnail") or {}).get("source") or ""
            if img and allowed_image_url(img):
                title = clean_text(p.get("title"), MAX_TITLE)
                return {"title": title, "img": img, "desc": clean_text(p.get("description"), 80),
                        "page": "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))}
        return None

    def fetch(self, url: str) -> bytes:
        """The picture at url (Wikimedia's picture servers only, redirects included) as a checked, shrunk PNG."""
        for _ in range(4):
            if not allowed_image_url(url):
                raise PictureError("not an allowed picture address")
            buf = bytearray()
            with self.client.stream("GET", url) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = str(r.url.join(r.headers["location"]))
                    continue
                r.raise_for_status()
                kind = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                if not kind.startswith("image/") or "svg" in kind:
                    raise PictureError("not a picture")
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES:
                        raise PictureError("too big")
            return to_png(bytes(buf))
        raise PictureError("too many redirects")


# ---------------- what's on the board (memory only) ----------------

class BoardStore:
    """The last few pictures, by a random id, for spidey to fetch (GET /api/board/<id>). Never written to disk."""

    def __init__(self, keep: int = 8):
        self.keep = keep
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def put(self, png: bytes) -> str:
        bid = uuid.uuid4().hex[:16]
        with self._lock:
            self._items[bid] = png
            while len(self._items) > self.keep:
                self._items.popitem(last=False)
        return bid

    def get(self, bid: str) -> bytes | None:
        if not re.fullmatch(r"[0-9a-f]{16}", str(bid or "")):
            return None
        with self._lock:
            return self._items.get(bid)


STORE = BoardStore(keep=24)       # board pictures and spidey's memes (a meme follows every reply)


def render_png(drawing: dict, scale: float = 2.0) -> bytes:
    """A checked drawing as a PNG (spidey's Save button; also handy for looking at a drawing in tests)."""
    from PIL import Image, ImageDraw, ImageFont
    d = validate_drawing(drawing)
    if not d:
        raise PictureError("nothing to draw")
    s = scale
    im = Image.new("RGB", (int(W * s), int(H * s)), d["bg"])
    dr = ImageDraw.Draw(im)
    for sh in d["shapes"]:
        p = [v * s for v in sh["p"]]
        if sh["k"] == "text":
            try:
                font = ImageFont.truetype("segoeui.ttf", max(6, int(sh["size"] * s)))
            except OSError:
                font = ImageFont.load_default()
            anchor = {"start": "ls", "middle": "ms", "end": "rs"}[sh["a"]]
            dr.text((p[0], p[1]), sh["text"], fill=sh["fill"], font=font, anchor=anchor)
            continue
        w = max(1, round(sh["w"] * s)) if sh["line"] else 0
        if sh["k"] in ("oval", "rect"):
            box = [p[0], p[1], max(p[0], p[2]), max(p[1], p[3])]
            (dr.ellipse if sh["k"] == "oval" else dr.rectangle)(box, fill=sh["fill"] or None, outline=sh["line"] or None,
                                                                width=w)
            continue
        pts = list(zip(p[0::2], p[1::2]))
        if sh["fill"] and len(pts) >= 3:
            dr.polygon(pts, fill=sh["fill"])
        if sh["line"] and w:
            dr.line(pts + ([pts[0]] if sh.get("closed") else []), fill=sh["line"], width=w, joint="curve")
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()
