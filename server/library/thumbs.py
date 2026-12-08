"""Picture thumbnails and the placeholder portrait (Phase 5, API.md "Pictures").

- thumbnail(src_path, cache_root, def_id, name, px): WebP bytes of a stored picture scaled to at most px on the
  longest side, cached at <cache_root>/<def id>/<picture stem>_<px>.webp (written atomically, made on first request).
  A picture never changes under the same name, so a cached file is never stale. Deleting the cache only costs time.
- drop(cache_root, def_id, names=None): remove cached thumbnails of some pictures (or of the whole definition).
- placeholder_png(px): a plain neutral portrait (head and shoulders on a grey background) drawn in code with Pillow.
  No downloaded art.
"""
import functools
import io
import os
import re
import shutil
import tempfile

from PIL import Image, ImageDraw

from . import images as imgs

DEF_ID_RE = re.compile(r"^[a-z]{3}_[a-z0-9]{4,32}$")
WEBP_QUALITY = 82


def _cache_dir(cache_root, def_id):
    if not DEF_ID_RE.match(def_id or ""):
        raise ValueError("bad definition id")
    base = os.path.abspath(cache_root)
    d = os.path.abspath(os.path.join(base, def_id))
    if os.path.dirname(d) != base:
        raise ValueError("bad definition id")
    return d


def cache_path(cache_root, def_id, name, px):
    if not imgs.IMG_NAME_RE.match(name or ""):
        raise ValueError("bad picture name")
    return os.path.join(_cache_dir(cache_root, def_id), f"{name[:-4]}_{int(px)}.webp")


def make_webp(png_bytes_or_path, px):
    """WebP bytes of a picture scaled down to at most px on the longest side (never scaled up)."""
    src = io.BytesIO(png_bytes_or_path) if isinstance(png_bytes_or_path, (bytes, bytearray)) else png_bytes_or_path
    with Image.open(src) as im:
        im.load()
        mode = "RGBA" if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info) else "RGB"
        im = im.convert(mode)
        if max(im.size) > px:
            im.thumbnail((px, px), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        im.save(out, format="WEBP", quality=WEBP_QUALITY, method=4)
    return out.getvalue()


def thumbnail(src_path, cache_root, def_id, name, px):
    """Cached WebP thumbnail bytes (see the module docstring). Raises FileNotFoundError if the picture is gone."""
    p = cache_path(cache_root, def_id, name, px)
    try:
        with open(p, "rb") as f:
            data = f.read()
        if data:
            return data
    except FileNotFoundError:
        pass
    if not os.path.isfile(src_path):
        raise FileNotFoundError(name)
    data = make_webp(src_path, int(px))
    folder = os.path.dirname(p)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
    except OSError:
        # a cache that cannot be written is not an error: the thumbnail is simply made again next time
        try:
            os.remove(tmp)
        except OSError:
            pass
    return data


def drop(cache_root, def_id, names=None):
    """Remove cached thumbnails: of the given picture names, or every one of the definition (names None)."""
    try:
        d = _cache_dir(cache_root, def_id)
    except ValueError:
        return
    if not os.path.isdir(d):
        return
    if names is None:
        shutil.rmtree(d, ignore_errors=True)
        return
    stems = {n[:-4] for n in names if imgs.IMG_NAME_RE.match(n or "")}
    for f in os.listdir(d):
        stem = f.rsplit("_", 1)[0]
        if stem in stems:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass


@functools.lru_cache(maxsize=8)
def placeholder_png(px):
    """A neutral placeholder portrait, px x px, as PNG bytes (drawn here; no outside art)."""
    px = int(px)
    s = 4 * px                                    # draw large, then scale down for smooth edges
    im = Image.new("RGB", (s, s), (214, 216, 222))
    d = ImageDraw.Draw(im)
    fg = (158, 163, 174)
    head_r = int(s * 0.19)
    cx, cy = s // 2, int(s * 0.40)
    d.ellipse((cx - head_r, cy - head_r, cx + head_r, cy + head_r), fill=fg)
    d.ellipse((int(s * 0.18), int(s * 0.66), int(s * 0.82), int(s * 1.22)), fill=fg)
    im = im.resize((px, px), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()
