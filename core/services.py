"""Photo processing: thumbnails, hashes, EXIF dates, face detection + clustering, search."""
import importlib.util
import io
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import imagehash
import numpy as np
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import close_old_connections
from django.utils import timezone
from PIL import Image, ImageOps

try:  # iPhone HEIC support
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    pass

from .models import Face, Person, Photo

log = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=1)  # one worker = jobs run one at a time, in order
_app = None
_app_failed = False


# ---------- helpers ----------
def exif_date(img):
    try:
        ex = img.getexif()
        s = ex.get_ifd(0x8769).get(36867) or ex.get(306)
        if s:
            return timezone.make_aware(datetime.strptime(str(s)[:19], "%Y:%m:%d %H:%M:%S"))
    except Exception:
        pass
    return None


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def jpeg_bytes(img, size, quality=85):
    im = img.copy()
    im.thumbnail((size, size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def export_bytes(photo, strip_gps):
    """Original file bytes. JPEGs have GPS location removed when the album asks for it."""
    with photo.original.open("rb") as f:
        data = f.read()
    if not strip_gps:
        return data
    try:
        img = Image.open(io.BytesIO(data))
        if img.format != "JPEG":
            return data
        ex = img.getexif()
        if 0x8825 not in ex:
            return data
        del ex[0x8825]
        out = io.BytesIO()
        img.save(out, "JPEG", exif=ex, quality=98, subsampling=0)
        return out.getvalue()
    except Exception:
        return data


# ---------- face engine (InsightFace, optional) ----------
def faces_installed():
    return importlib.util.find_spec("insightface") is not None


def _engine():
    global _app, _app_failed
    if _app is not None:
        return _app
    if _app_failed:
        return None
    try:
        from insightface.app import FaceAnalysis
        app = FaceAnalysis(name=settings.FACE_MODEL, providers=["CPUExecutionProvider"])
        app.prepare(ctx_id=-1, det_size=(640, 640))
        _app = app
    except Exception as e:
        log.warning("Face engine unavailable: %s", e)
        _app_failed = True
    return _app


def detect_faces(img):
    """-> list of (embedding float32[512] normalised, (x1,y1,x2,y2) as 0..1 fractions)."""
    app = _engine()
    if app is None:
        return []
    arr = np.asarray(img.convert("RGB"))[:, :, ::-1].copy()  # RGB -> BGR
    h, w = arr.shape[:2]
    out = []
    for f in app.get(arr):
        x1, y1, x2, y2 = [float(v) for v in f.bbox]
        if f.det_score < 0.5 or min(x2 - x1, y2 - y1) < 40:
            continue
        box = (max(x1, 0) / w, max(y1, 0) / h, min(x2, w) / w, min(y2, h) / h)
        out.append((np.asarray(f.normed_embedding, dtype="float32"), box))
    return out


def embed_selfie(data):
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.thumbnail((1280, 1280))
    found = detect_faces(img)
    if not found:
        return None
    return max(found, key=lambda t: (t[1][2] - t[1][0]) * (t[1][3] - t[1][1]))[0]


# ---------- clustering + search ----------
def recluster(album):
    """Assign every unassigned face to its nearest known person, or start a new person."""
    todo = list(Face.objects.filter(photo__album=album, person__isnull=True))
    if not todo:
        return
    known = list(Face.objects.filter(photo__album=album, person__isnull=False).values_list("embedding", "person_id"))
    mat = [np.frombuffer(bytes(e), dtype="float32") for e, _ in known]
    owners = [p for _, p in known]
    for f in todo:
        v = np.frombuffer(bytes(f.embedding), dtype="float32")
        pid = None
        if mat:
            sims = np.stack(mat) @ v
            j = int(np.argmax(sims))
            if sims[j] >= settings.FACE_MATCH_THRESHOLD:
                pid = owners[j]
        if pid is None:
            pid = Person.objects.create(album=album).pk
        f.person_id = pid
        f.save(update_fields=["person"])
        mat.append(v)
        owners.append(pid)


def search_faces(album, emb):
    """Find a selfie in the album. Returns (photo_ids, best_person_id)."""
    rows = list(Face.objects.filter(photo__album=album).values_list("id", "embedding", "person_id", "photo_id"))
    if not rows:
        return set(), None
    sims = np.stack([np.frombuffer(bytes(r[1]), dtype="float32") for r in rows]) @ emb
    hit = [i for i, s in enumerate(sims) if s >= settings.FACE_MATCH_THRESHOLD]
    if not hit:
        return set(), None
    persons = {rows[i][2] for i in hit if rows[i][2]}
    photo_ids = {rows[i][3] for i in hit}
    if persons:
        photo_ids |= set(Face.objects.filter(person_id__in=persons).values_list("photo_id", flat=True))
    best = rows[int(np.argmax(sims))][2]
    return photo_ids, best


def drop_empty_persons(album):
    Person.objects.filter(album=album, faces__isnull=True).delete()


# ---------- pipeline ----------
def process_photo(pid):
    photo = Photo.objects.select_related("album", "uploader").get(pk=pid)
    try:
        with photo.original.open("rb") as f:
            raw = Image.open(io.BytesIO(f.read()))
            raw.load()
        taken = exif_date(raw)
        img = ImageOps.exif_transpose(raw).convert("RGB")
        photo.width, photo.height = img.size
        photo.phash = str(imagehash.phash(img))
        photo.taken_at = taken
        photo.thumb.save("t.jpg", ContentFile(jpeg_bytes(img, 480)), save=False)
        photo.preview.save("p.jpg", ContentFile(jpeg_bytes(img, 1600, 88)), save=False)
        photo.status = Photo.DONE
        photo.save()
        if photo.uploader and photo.uploader.face_consent:
            prev = Image.open(photo.preview.path).convert("RGB")
            for emb, (x1, y1, x2, y2) in detect_faces(prev):
                Face.objects.create(photo=photo, embedding=emb.tobytes(), x1=x1, y1=y1, x2=x2, y2=y2)
            recluster(photo.album)
    except Exception:
        log.exception("Processing failed for photo %s", pid)
        Photo.objects.filter(pk=pid).update(status=Photo.ERROR)


def _run(pid):
    close_old_connections()
    try:
        process_photo(pid)
    finally:
        close_old_connections()


def enqueue(pid):
    if settings.PROCESS_SYNC:
        process_photo(pid)
    else:
        _executor.submit(_run, pid)


# ---------- duplicates ----------
def duplicate_groups(album):
    photos = list(Photo.objects.filter(album=album, status=Photo.DONE).select_related("uploader"))
    parent = {p.id: p.id for p in photos}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(photos):
        for b in photos[i + 1:]:
            if a.sha256 == b.sha256 or (a.phash and b.phash and hamming(a.phash, b.phash) <= settings.DUP_HAMMING):
                parent[find(b.id)] = find(a.id)
    buckets = {}
    for p in photos:
        buckets.setdefault(find(p.id), []).append(p)
    groups = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        best = max(members, key=lambda p: (p.width * p.height, p.size))
        exact = len({p.sha256 for p in members}) == 1
        groups.append({"photos": members, "best": best.id, "exact": exact, "ids": ",".join(str(p.id) for p in members)})
    return groups
