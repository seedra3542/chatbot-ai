"""Picture uploads: checked, cleaned and re-saved as PNG under a generated name (STRUCTURE.md, Phase 4).

Rules:
- PNG, JPEG or WebP in. At most 10 MB and 4096 x 4096 px. Anything else is refused with ImageError.
- The file is decoded twice: verify() first, then re-opened and fully loaded. Decompression bombs are refused.
- EXIF rotation is applied, then the picture is rebuilt from raw pixels, so no metadata (EXIF, ICC, text) survives.
- Saved as <definition dir>/images/img_<12 hex>.png. The uploaded file name is never used in any path.

Slots on a definition's "images" dict:
- character: avatar, expression:<neutral|happy|angry|sad>, gallery
- persona:   avatar
- story:     cover
"""
import io
import os
import re
import secrets
import tempfile
import warnings

from PIL import Image, ImageOps

from ..engine.models import EXPRESSIONS

MAX_BYTES = 10 * 1024 * 1024
MAX_SIDE = 4096
ALLOWED_FORMATS = ("PNG", "JPEG", "WEBP")
IMG_NAME_RE = re.compile(r"^img_[0-9a-f]{12}\.png$")

# Pillow warns above MAX_IMAGE_PIXELS and raises above twice that. Our own limit is 4096 x 4096, so anything above
# that pixel count is refused (the warning is turned into an error in decode()).
Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE

SLOTS = {
    "character": ("avatar", "gallery") + tuple(f"expression:{e}" for e in EXPRESSIONS),
    "persona": ("avatar",),
    "story": ("cover",),
}


class ImageError(ValueError):
    """The picture was refused. The message is safe to show to the person."""


def new_name():
    return f"img_{secrets.token_hex(6)}.png"


def _read_source(src):
    if isinstance(src, (bytes, bytearray)):
        data = bytes(src)
    else:
        try:
            size = os.path.getsize(src)
        except OSError as e:
            raise ImageError(f"could not read the picture: {e.strerror or e}") from e
        if size > MAX_BYTES:
            raise ImageError(f"picture is too large ({size // 1024} KB); the limit is {MAX_BYTES // (1024 * 1024)} MB")
        with open(src, "rb") as f:
            data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ImageError(f"picture is too large; the limit is {MAX_BYTES // (1024 * 1024)} MB")
    if not data:
        raise ImageError("picture file is empty")
    return data


def decode(src, max_side=None):
    """Check a picture (a path or bytes) and return clean PNG bytes. Raises ImageError.
    max_side: when given, a picture larger than that on its longest side is scaled down to it (aspect ratio
    kept). Phase 5 API uploads and imports use [api] max_stored_px (2048); None keeps the size."""
    data = _read_source(src)
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(data), formats=list(ALLOWED_FORMATS)) as im:
                fmt = im.format
                w, h = im.size
                # A JPEG with an MPF block (phone photos with a gain map or depth picture) opens as "MPO": it is
                # a JPEG, and only its first picture is kept
                if fmt not in ALLOWED_FORMATS + ("MPO",):
                    raise ImageError("only PNG, JPEG or WebP pictures are allowed")
                if w < 1 or h < 1 or w > MAX_SIDE or h > MAX_SIDE:
                    raise ImageError(f"picture is {w}x{h} px; the limit is {MAX_SIDE}x{MAX_SIDE}")
                im.verify()
            with Image.open(io.BytesIO(data), formats=list(ALLOWED_FORMATS)) as im:
                if im.size != (w, h) or im.format != fmt:
                    raise ImageError("picture changed between checks")
                im.seek(0)                       # animated WebP/PNG: first frame only
                im.load()
                im = ImageOps.exif_transpose(im)
                alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
                mode = "RGBA" if alpha else "RGB"
                im = im.convert(mode)
                clean = Image.frombytes(mode, im.size, im.tobytes())      # pixels only: no metadata carried over
                if max_side and max(clean.size) > int(max_side):
                    clean.thumbnail((int(max_side), int(max_side)), Image.Resampling.LANCZOS)
        except ImageError:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as e:
            raise ImageError(f"picture is too large to open safely ({e.__class__.__name__})") from e
        except Image.UnidentifiedImageError as e:
            raise ImageError("not a PNG, JPEG or WebP picture") from e
        except (OSError, SyntaxError, ValueError, EOFError, MemoryError) as e:
            raise ImageError(f"picture is damaged or not a real picture ({e.__class__.__name__})") from e
    out = io.BytesIO()
    clean.save(out, format="PNG", optimize=False)
    return out.getvalue()


def save_png(png_bytes, images_dir):
    """Write already-checked PNG bytes under a new generated name (atomic). Returns the file name."""
    os.makedirs(images_dir, exist_ok=True)
    for _ in range(20):
        name = new_name()
        path = os.path.join(images_dir, name)
        if not os.path.exists(path):
            break
    else:  # pragma: no cover
        raise ImageError("could not pick a free picture name")
    fd, tmp = tempfile.mkstemp(dir=images_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(png_bytes)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return name


def import_picture(src, images_dir):
    """Check a picture and save it under images_dir. Returns the generated file name."""
    return save_png(decode(src), images_dir)


# ---------------------------------------------------------------------- slots on an "images" dict
def check_slot(kind, slot):
    if slot not in SLOTS.get(kind, ()):
        raise ImageError(f"a {kind} has no picture slot {slot!r}; use one of: {', '.join(SLOTS.get(kind, ()))}")


def set_slot(images, slot, name):
    """Put a file name in a slot (gallery appends). Returns the file names the slot no longer uses."""
    if not IMG_NAME_RE.match(name or ""):
        raise ImageError(f"bad picture name {name!r}")
    if slot == "gallery":
        g = images.setdefault("gallery", [])
        if name not in g:
            g.append(name)
        return []
    if slot.startswith("expression:"):
        ex = images.setdefault("expressions", {e: "" for e in EXPRESSIONS})
        old = ex.get(slot.split(":", 1)[1], "")
        ex[slot.split(":", 1)[1]] = name
    else:
        old = images.get(slot, "")
        images[slot] = name
    return [old] if old and old != name else []


def clear_slot(images, slot, name=None):
    """Empty a slot (for gallery: remove `name`, or all of it). Returns the file names removed from the slot."""
    if slot == "gallery":
        g = images.get("gallery", [])
        gone = [n for n in g if name is None or n == name]
        images["gallery"] = [n for n in g if n not in gone]
        return gone
    if slot.startswith("expression:"):
        ex = images.setdefault("expressions", {e: "" for e in EXPRESSIONS})
        k = slot.split(":", 1)[1]
        old = ex.get(k, "")
        ex[k] = ""
    else:
        old = images.get(slot, "")
        images[slot] = ""
    return [old] if old else []


def referenced(images):
    """Every picture file name a definition's images dict points at."""
    out = set()
    if not isinstance(images, dict):
        return out
    for k, v in images.items():
        if isinstance(v, str) and v:
            out.add(v)
        elif isinstance(v, list):
            out.update(x for x in v if isinstance(x, str) and x)
        elif isinstance(v, dict):
            out.update(x for x in v.values() if isinstance(x, str) and x)
    return out


def slots_using(images, name):
    """Slots that reference a file name."""
    out = []
    for k, v in (images or {}).items():
        if isinstance(v, str) and v == name:
            out.append(k)
        elif isinstance(v, list) and name in v:
            out.append(k)
        elif isinstance(v, dict):
            out += [f"expression:{e}" for e, x in v.items() if x == name]
    return out


def resolve(images, expression="neutral"):
    """The picture to show for a speaker: expression -> neutral -> avatar -> None (None means the placeholder)."""
    images = images if isinstance(images, dict) else {}
    ex = images.get("expressions") if isinstance(images.get("expressions"), dict) else {}
    for cand in (ex.get(expression), ex.get("neutral"), images.get("avatar"), images.get("cover")):
        if isinstance(cand, str) and IMG_NAME_RE.match(cand):
            return cand
    return None


def resolve_path(definition_dir, images, expression="neutral"):
    """Like resolve(), but returns the full path, and skips names whose file is missing."""
    images = images if isinstance(images, dict) else {}
    ex = images.get("expressions") if isinstance(images.get("expressions"), dict) else {}
    for cand in (ex.get(expression), ex.get("neutral"), images.get("avatar"), images.get("cover")):
        if isinstance(cand, str) and IMG_NAME_RE.match(cand):
            p = os.path.join(definition_dir, "images", cand)
            if os.path.isfile(p):
                return p
    return None
