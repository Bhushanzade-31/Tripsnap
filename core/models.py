import secrets
import uuid

from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone


def new_invite_code():
    return secrets.token_urlsafe(16)


def original_path(instance, filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "jpg"
    return f"albums/{instance.album_id}/orig/{uuid.uuid4().hex}.{ext[:5]}"


def thumb_path(instance, filename):
    return f"albums/{instance.album_id}/thumb/{uuid.uuid4().hex}.jpg"


def preview_path(instance, filename):
    return f"albums/{instance.album_id}/prev/{uuid.uuid4().hex}.jpg"


class Album(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    invite_code = models.CharField(max_length=40, unique=True, default=new_invite_code)
    passkey_hash = models.CharField(max_length=256)
    strip_gps = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name

    def set_passkey(self, raw):
        self.passkey_hash = make_password(raw)

    def check_passkey(self, raw):
        return check_password(raw, self.passkey_hash)

    @property
    def is_expired(self):
        return bool(self.expires_at and self.expires_at <= timezone.now())


class Person(models.Model):
    """One face cluster = one person in the album."""
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="persons")
    label = models.CharField(max_length=60, blank=True)

    @property
    def display(self):
        return self.label or f"Person {self.pk}"

    def __str__(self):
        return self.display


class Member(models.Model):
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="members")
    name = models.CharField(max_length=60)
    is_owner = models.BooleanField(default=False)
    face_consent = models.BooleanField(default=False)
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="claimed_by")
    joined_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.album})"


class Photo(models.Model):
    PENDING, DONE, ERROR = "pending", "done", "error"
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="photos")
    uploader = models.ForeignKey(Member, null=True, blank=True, on_delete=models.SET_NULL, related_name="photos")
    original = models.FileField(upload_to=original_path, max_length=255)
    thumb = models.ImageField(upload_to=thumb_path, null=True, blank=True, max_length=255)
    preview = models.ImageField(upload_to=preview_path, null=True, blank=True, max_length=255)
    filename = models.CharField(max_length=255)
    size = models.BigIntegerField(default=0)
    width = models.IntegerField(default=0)
    height = models.IntegerField(default=0)
    sha256 = models.CharField(max_length=64, db_index=True)
    phash = models.CharField(max_length=16, blank=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, default=PENDING)

    class Meta:
        ordering = ["taken_at", "uploaded_at", "id"]

    @property
    def sort_time(self):
        return self.taken_at or self.uploaded_at


class Face(models.Model):
    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="faces")
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="faces")
    embedding = models.BinaryField()          # 512 x float32 (ArcFace), L2-normalised
    x1 = models.FloatField()
    y1 = models.FloatField()
    x2 = models.FloatField()
    y2 = models.FloatField()
