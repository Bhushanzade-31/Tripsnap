import io
import tempfile
import time
import zipfile
from datetime import timedelta
from functools import wraps
from hashlib import sha256 as _sha256
from itertools import groupby

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.db.models import Count, Min
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from PIL import Image

from . import services
from .models import Album, Face, Member, Person, Photo, new_invite_code

ALLOWED_EXT = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif", "bmp", "tif", "tiff"}


# ---------- access helpers ----------
def member_required(view):
    @wraps(view)
    def wrapper(request, aid, *args, **kwargs):
        album = get_object_or_404(Album, pk=aid)
        if album.is_expired:
            raise Http404("Album expired")
        mid = request.session.get(f"m:{aid}")
        member = Member.objects.filter(pk=mid, album=album).first() if mid else None
        if not member:
            messages.error(request, "Open the invite link you were sent to join this album.")
            return redirect("home")
        return view(request, album, member, *args, **kwargs)
    return wrapper


def join_session(request, album, member):
    request.session[f"m:{album.id}"] = member.pk


def has_download_token(request, album):
    return request.session.get(f"dl:{album.id}", 0) > time.time()


def client_ip(request):
    return request.META.get("REMOTE_ADDR", "?")


def try_passkey(request, album, raw):
    """Check a passkey with brute-force protection. Returns (ok, error_message)."""
    ip = client_ip(request)
    lock_key = f"pk-lock:{album.id}:{ip}"
    fail_key = f"pk-fail:{album.id}:{ip}"
    if cache.get(lock_key):
        return False, "Too many wrong attempts. Try again in 15 minutes."
    if album.check_passkey(raw):
        cache.delete(fail_key)
        return True, ""
    fails = cache.get(fail_key, 0) + 1
    cache.set(fail_key, fails, settings.PASSKEY_LOCKOUT_SECONDS)
    if fails >= settings.PASSKEY_MAX_TRIES:
        cache.set(lock_key, True, settings.PASSKEY_LOCKOUT_SECONDS)
        return False, "Too many wrong attempts. Locked for 15 minutes."
    return False, f"Wrong passkey. {settings.PASSKEY_MAX_TRIES - fails} tries left."


def is_locked(request, album):
    return bool(cache.get(f"pk-lock:{album.id}:{client_ip(request)}"))


# ---------- landing / join ----------
def home(request):
    if request.method == "POST":
        name = request.POST.get("album_name", "").strip()[:100]
        you = request.POST.get("your_name", "").strip()[:60]
        passkey = request.POST.get("passkey", "")
        if not (name and you and len(passkey) >= 4):
            messages.error(request, "Fill every field. The download passkey needs at least 4 characters.")
        else:
            album = Album(name=name)
            album.set_passkey(passkey)
            album.save()
            member = Member.objects.create(album=album, name=you, is_owner=True,
                                           face_consent=bool(request.POST.get("consent")))
            join_session(request, album, member)
            return redirect("album", aid=album.id)
    return render(request, "core/home.html")


def join(request, code):
    album = get_object_or_404(Album, invite_code=code)
    if album.is_expired:
        raise Http404("Album expired")
    mid = request.session.get(f"m:{album.id}")
    if mid and Member.objects.filter(pk=mid, album=album).exists():
        return redirect("album", aid=album.id)
    if request.method == "POST":
        name = request.POST.get("name", "").strip()[:60]
        if not name:
            messages.error(request, "Please enter your name.")
        else:
            ok, err = try_passkey(request, album, request.POST.get("passkey", ""))
            if not ok:
                messages.error(request, err)
            else:
                member = Member.objects.create(album=album, name=name, face_consent=bool(request.POST.get("consent")))
                join_session(request, album, member)
                return redirect("album", aid=album.id)
    return render(request, "core/join.html", {"album": album, "locked": is_locked(request, album)})


# ---------- gallery ----------
@member_required
def album_view(request, album, member):
    tab = request.GET.get("tab", "all")
    photos = album.photos.select_related("uploader")
    ctx = {"album": album, "member": member, "tab": tab,
           "pending": photos.filter(status=Photo.PENDING).count(),
           "total": photos.count(),
           "faces_installed": services.faces_installed(),
           "invite_url": request.build_absolute_uri(reverse("join", args=[album.invite_code])),
           "unlocked": has_download_token(request, album)}
    if tab == "people":
        persons = (Person.objects.filter(album=album).annotate(n=Count("faces__photo", distinct=True), cover=Min("faces__id"))
                   .filter(n__gt=0).order_by("-n"))
        ctx["persons"] = persons
        try:
            sel = persons.filter(pk=int(request.GET.get("person", ""))).first()
        except ValueError:
            sel = None
        ctx["selected"] = sel
        if sel:
            ctx["photos"] = photos.filter(faces__person=sel).distinct()
            ctx["others"] = persons.exclude(pk=sel.pk)
    elif tab == "dups":
        ctx["groups"] = services.duplicate_groups(album)
    else:
        mine = request.GET.get("mine") == "1"
        qs = photos.filter(uploader=member) if mine else photos
        items = sorted(qs, key=lambda p: p.sort_time)
        ctx["mine"] = mine
        ctx["days"] = [(d, list(g)) for d, g in groupby(items, key=lambda p: timezone.localtime(p.sort_time).date())]
    return render(request, "core/album.html", ctx)


@member_required
def status(request, album, member):
    return JsonResponse({"pending": album.photos.filter(status=Photo.PENDING).count()})


@member_required
@require_POST
def upload(request, album, member):
    f = request.FILES.get("file")
    if not f:
        return HttpResponseBadRequest("No file")
    ext = f.name.rsplit(".", 1)[-1].lower() if "." in f.name else ""
    if ext not in ALLOWED_EXT:
        return JsonResponse({"ok": False, "error": "Only photos are supported"}, status=400)
    if f.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
        return JsonResponse({"ok": False, "error": f"File over {settings.MAX_UPLOAD_MB} MB"}, status=400)
    h = _sha256()
    for chunk in f.chunks():
        h.update(chunk)
    f.seek(0)
    digest = h.hexdigest()
    dup = Photo.objects.filter(album=album, sha256=digest).exists()
    photo = Photo(album=album, uploader=member, filename=f.name[:255], size=f.size, sha256=digest)
    photo.original.save(f.name, f, save=False)
    photo.save()
    services.enqueue(photo.pk)
    return JsonResponse({"ok": True, "id": photo.pk, "duplicate": dup})


# ---------- private media ----------
@member_required
def media(request, album, member, pid, kind):
    photo = get_object_or_404(Photo, pk=pid, album=album)
    field = {"thumb": photo.thumb, "preview": photo.preview}.get(kind)
    if not field:
        raise Http404
    resp = FileResponse(field.open("rb"), content_type="image/jpeg")
    resp["Cache-Control"] = "private, max-age=3600"
    return resp


@member_required
def face_crop(request, album, member, fid):
    face = get_object_or_404(Face, pk=fid, photo__album=album)
    img = Image.open(face.photo.preview.path).convert("RGB")
    w, h = img.size
    cx, cy = (face.x1 + face.x2) / 2 * w, (face.y1 + face.y2) / 2 * h
    half = max(face.x2 - face.x1, face.y2 - face.y1) * max(w, h) * 0.5 * 1.4
    half = max(half, 1)
    crop = img.crop((int(cx - half), int(cy - half), int(cx + half), int(cy + half))).resize((160, 160))
    buf = io.BytesIO()
    crop.save(buf, "JPEG", quality=85)
    resp = HttpResponse(buf.getvalue(), content_type="image/jpeg")
    resp["Cache-Control"] = "private, max-age=3600"
    return resp


def can_delete(member, photo):
    return member.is_owner or photo.uploader_id == member.id


@member_required
@require_POST
def delete_photo(request, album, member, pid):
    photo = get_object_or_404(Photo, pk=pid, album=album)
    if not can_delete(member, photo):
        messages.error(request, "Only the uploader or the album owner can delete a photo.")
    else:
        photo.delete()
        services.drop_empty_persons(album)
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = reverse("album", args=[album.id])
    return redirect(nxt)


@member_required
@require_POST
def dedupe(request, album, member):
    try:
        ids = [int(x) for x in request.POST.get("ids", "").split(",") if x]
        keep = int(request.POST.get("keep", ""))
    except ValueError:
        return HttpResponseBadRequest("Bad request")
    removed = skipped = 0
    for p in Photo.objects.filter(album=album, pk__in=ids).exclude(pk=keep):
        if can_delete(member, p):
            p.delete()
            removed += 1
        else:
            skipped += 1
    services.drop_empty_persons(album)
    messages.success(request, f"Removed {removed} duplicate(s)." + (f" {skipped} belong to other friends, so they were kept." if skipped else ""))
    return redirect(reverse("album", args=[album.id]) + "?tab=dups")


# ---------- passkey-protected downloads ----------
@member_required
def unlock(request, album, member):
    nxt = request.GET.get("next") or request.POST.get("next") or reverse("album", args=[album.id])
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = reverse("album", args=[album.id])
    if request.method == "POST":
        ok, err = try_passkey(request, album, request.POST.get("passkey", ""))
        if ok:
            request.session[f"dl:{album.id}"] = time.time() + settings.DOWNLOAD_TOKEN_SECONDS
            return redirect(nxt)
        messages.error(request, err)
    return render(request, "core/unlock.html", {"album": album, "member": member, "next": nxt, "locked": is_locked(request, album)})


def _need_unlock(request, album):
    return redirect(reverse("unlock", args=[album.id]) + "?next=" + request.get_full_path())


@member_required
def download_photo(request, album, member, pid):
    if not has_download_token(request, album):
        return _need_unlock(request, album)
    photo = get_object_or_404(Photo, pk=pid, album=album)
    data = services.export_bytes(photo, album.strip_gps)
    resp = HttpResponse(data, content_type="application/octet-stream")
    resp["Content-Disposition"] = f'attachment; filename="{photo.filename.replace(chr(34), "")}"'
    return resp


@member_required
def download_zip(request, album, member):
    if not has_download_token(request, album):
        return _need_unlock(request, album)
    who = request.GET.get("person", "all")
    qs = Photo.objects.filter(album=album)
    label = "all-photos"
    if who == "me":
        if not member.person_id:
            messages.error(request, "Tap “This is me” on your face in the People tab first.")
            return redirect(reverse("album", args=[album.id]) + "?tab=people")
        qs = qs.filter(faces__person=member.person).distinct()
        label = "my-photos"
    elif who.isdigit():
        person = get_object_or_404(Person, pk=int(who), album=album)
        qs = qs.filter(faces__person=person).distinct()
        label = person.display.replace(" ", "-")
    elif who == "uploads":
        qs = qs.filter(uploader=member)
        label = "my-uploads"
    tmp = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
        for p in qs.filter(status=Photo.DONE):
            zf.writestr(f"{p.id}_{p.filename}", services.export_bytes(p, album.strip_gps))
    tmp.seek(0)
    return FileResponse(tmp, as_attachment=True, filename=f"{album.name}-{label}.zip".replace(" ", "_"))


# ---------- people / selfie search ----------
@member_required
@require_POST
def person_action(request, album, member, pid):
    person = get_object_or_404(Person, pk=pid, album=album)
    act = request.POST.get("action")
    target = person
    if act == "rename":
        person.label = request.POST.get("label", "").strip()[:60]
        person.save()
    elif act == "claim":
        member.person = person
        member.save()
        messages.success(request, "Done. “My photos” now uses this face.")
    elif act == "merge":
        other = get_object_or_404(Person, pk=request.POST.get("target"), album=album)
        Face.objects.filter(person=person).update(person=other)
        Member.objects.filter(person=person).update(person=other)
        person.delete()
        target = other
    return redirect(reverse("album", args=[album.id]) + f"?tab=people&person={target.pk}")


@member_required
def find_me(request, album, member):
    ctx = {"album": album, "member": member, "installed": services.faces_installed()}
    if request.method == "POST":
        f = request.FILES.get("selfie")
        if not member.face_consent:
            messages.error(request, "Turn on face recognition for your account in Settings first.")
        elif not f:
            messages.error(request, "Take or choose a selfie.")
        else:
            try:
                emb = services.embed_selfie(f.read())  # selfie is never stored
            except Exception:
                emb = None
            if emb is None:
                messages.error(request, "No face found. Try a clear, front-facing selfie (and make sure face recognition is installed).")
            else:
                ids, best = services.search_faces(album, emb)
                ctx.update(searched=True, photos=Photo.objects.filter(pk__in=ids).order_by("taken_at", "id"), best=best)
    return render(request, "core/findme.html", ctx)


# ---------- settings & privacy ----------
@member_required
def settings_view(request, album, member):
    if request.method == "POST":
        act = request.POST.get("action")
        owner_only = {"passkey", "strip", "reset_invite", "expiry", "remove", "delete_album"}
        if act in owner_only and not member.is_owner:
            messages.error(request, "Only the album owner can do that.")
        elif act == "consent_on":
            member.face_consent = True
            member.save()
            messages.success(request, "Face recognition is on for your uploads and selfie search.")
        elif act == "consent_off":
            member.face_consent = False
            member.save()
            messages.success(request, "Face recognition is off for your uploads. Existing data stays until you delete it below.")
        elif act == "delete_faces":
            if member.person_id:
                person = member.person
                member.person = None
                member.save()
                Face.objects.filter(person=person).delete()
                person.delete()
            Face.objects.filter(photo__uploader=member).delete()
            services.drop_empty_persons(album)
            member.face_consent = False
            member.save()
            messages.success(request, "Your face data was deleted and face recognition is off.")
        elif act == "leave":
            if member.is_owner and album.members.count() > 1:
                messages.error(request, "Owner can't leave while others are in the album. Delete the album instead.")
            else:
                if request.POST.get("delete_photos"):
                    for p in member.photos.all():
                        p.delete()
                member.delete()
                request.session.pop(f"m:{album.id}", None)
                messages.success(request, "You left the album.")
                return redirect("home")
        elif act == "passkey":
            new = request.POST.get("passkey", "")
            if len(new) < 4:
                messages.error(request, "Passkey needs at least 4 characters.")
            else:
                album.set_passkey(new)
                album.save()
                messages.success(request, "Download passkey changed.")
        elif act == "strip":
            album.strip_gps = bool(request.POST.get("strip_gps"))
            album.save()
        elif act == "reset_invite":
            album.invite_code = new_invite_code()
            album.save()
            messages.success(request, "Invite link reset. The old link no longer works.")
        elif act == "expiry":
            days = request.POST.get("days", "")
            album.expires_at = timezone.now() + timedelta(days=int(days)) if days.isdigit() and int(days) > 0 else None
            album.save()
            messages.success(request, "Expiry updated.")
        elif act == "remove":
            m = Member.objects.filter(pk=request.POST.get("member"), album=album, is_owner=False).first()
            if m:
                m.delete()
        elif act == "delete_album":
            album.photos.all().delete()
            album.delete()
            return redirect("home")
        return redirect("settings", aid=album.id)
    return render(request, "core/settings.html", {
        "album": album, "member": member, "members": album.members.all(),
        "invite_url": request.build_absolute_uri(reverse("join", args=[album.invite_code])),
        "faces_installed": services.faces_installed(),
    })