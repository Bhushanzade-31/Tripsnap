import io

import numpy as np
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from . import services
from .models import Album, Face, Member, Person, Photo


def jpg(color=(200, 50, 50), size=(300, 200), name="a.jpg", gps=False, noise=False):
    img = Image.new("RGB", size, color)
    if noise:
        px = img.load()
        for x in range(size[0]):
            for y in range(size[1]):
                px[x, y] = ((x * 7) % 256, (y * 13) % 256, (x * y) % 256)
    buf = io.BytesIO()
    kw = {}
    if gps:
        ex = Image.Exif()
        ex[0x8825] = {1: "N", 2: (12.0, 58.0, 0.0), 3: "E", 4: (77.0, 35.0, 0.0)}
        kw["exif"] = ex
    img.save(buf, "JPEG", **kw)
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")


@override_settings(PROCESS_SYNC=True, MEDIA_ROOT="/tmp/tripsnap-test-media")
class FlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = self.client
        self.c.post(reverse("home"), {"album_name": "Goa", "your_name": "Rahul", "passkey": "secret1", "consent": "1"})
        self.album = Album.objects.get()
        self.owner = Member.objects.get()

    def up(self, f):
        return self.c.post(reverse("upload", args=[self.album.id]), {"file": f})

    def test_private_without_session(self):
        from django.test import Client
        r = Client().get(reverse("album", args=[self.album.id]))
        self.assertRedirects(r, reverse("home"), fetch_redirect_response=False)

    def test_join_and_upload_processing(self):
        f = Client = None
        from django.test import Client
        friend = Client()
        join_url = reverse("join", args=[self.album.invite_code])
        r = friend.post(join_url, {"name": "Priya"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Member.objects.filter(album=self.album, name="Priya").exists())
        r = friend.post(join_url, {"name": "Priya", "passkey": "secret1"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Member.objects.filter(album=self.album, name="Priya").exists())
        r = self.up(jpg(noise=True))
        self.assertTrue(r.json()["ok"])
        p = Photo.objects.get()
        self.assertEqual(p.status, "done")
        self.assertTrue(p.thumb and p.preview and p.phash)
        self.assertEqual(self.c.get(reverse("media", args=[self.album.id, p.id, "thumb"])).status_code, 200)
        self.assertNotEqual(friend.get(reverse("media", args=[self.album.id, p.id, "thumb"])).status_code, 404)

    def test_duplicates(self):
        data = jpg(noise=True).read()
        r1 = self.up(SimpleUploadedFile("a.jpg", data, "image/jpeg"))
        r2 = self.up(SimpleUploadedFile("b.jpg", data, "image/jpeg"))
        self.assertFalse(r1.json()["duplicate"])
        self.assertTrue(r2.json()["duplicate"])
        groups = services.duplicate_groups(self.album)
        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0]["exact"])
        keep = groups[0]["best"]
        self.c.post(reverse("dedupe", args=[self.album.id]), {"ids": groups[0]["ids"], "keep": keep})
        self.assertEqual(Photo.objects.count(), 1)

    def test_passkey_gate_lockout_and_gps_strip(self):
        self.up(jpg(gps=True))
        p = Photo.objects.get()
        url = reverse("download_photo", args=[self.album.id, p.id])
        self.assertEqual(self.c.get(url).status_code, 302)           # redirected to unlock
        self.assertEqual(self.c.get(reverse("download_zip", args=[self.album.id])).status_code, 302)
        unlock = reverse("unlock", args=[self.album.id])
        self.c.post(unlock, {"passkey": "wrong"})
        self.assertEqual(self.c.get(url).status_code, 302)
        r = self.c.post(unlock, {"passkey": "secret1", "next": url})
        self.assertRedirects(r, url, fetch_redirect_response=False)
        out = self.c.get(url)
        self.assertEqual(out.status_code, 200)
        img = Image.open(io.BytesIO(out.content))
        self.assertNotIn(0x8825, img.getexif())                      # GPS removed
        self.assertEqual(self.c.get(reverse("download_zip", args=[self.album.id])).status_code, 200)
        # lockout after 5 wrong tries, even the right passkey is refused
        from django.test import Client
        c2 = Client()
        c2.post(reverse("join", args=[self.album.invite_code]), {"name": "Aman", "passkey": "secret1"})
        for _ in range(5):
            c2.post(unlock, {"passkey": "nope"})
        c2.post(unlock, {"passkey": "secret1"})
        self.assertEqual(c2.get(url).status_code, 302)

    def test_face_clustering_and_selfie_search(self):
        rng = np.random.default_rng(1)
        def vec(base, noise=0.05):
            v = base + rng.normal(0, noise, 512)
            return (v / np.linalg.norm(v)).astype("float32")
        a, b = rng.normal(size=512), rng.normal(size=512)
        queue = [[vec(a)], [vec(a), vec(b)], [vec(b)]]
        def fake_detect(img):
            return [(v, (0.3, 0.3, 0.6, 0.6)) for v in queue.pop(0)]
        orig = services.detect_faces
        services.detect_faces = fake_detect
        try:
            for i in range(3):
                self.up(jpg(color=(i * 80, 20, 20), noise=True, name=f"{i}.jpg"))
        finally:
            services.detect_faces = orig
        self.assertEqual(Person.objects.count(), 2)
        counts = sorted(Person.objects.values_list("faces__photo", flat=True).count() for _ in [0])
        ids, best = services.search_faces(self.album, vec(a))
        self.assertEqual(len(ids), 2)                                # person A is in 2 photos
        self.assertIsNotNone(best)
        # people tab + face crop render
        self.assertEqual(self.c.get(reverse("album", args=[self.album.id]) + "?tab=people").status_code, 200)
        face = Face.objects.first()
        self.assertEqual(self.c.get(reverse("face_crop", args=[self.album.id, face.id])).status_code, 200)
        # delete my face data
        self.c.post(reverse("person_action", args=[self.album.id, best]), {"action": "claim"})
        self.c.post(reverse("settings", args=[self.album.id]), {"action": "delete_faces"})
        self.assertFalse(Face.objects.filter(person_id=best).exists())

    def test_pages_render(self):
        self.up(jpg(noise=True))
        for url in [reverse("album", args=[self.album.id]), reverse("album", args=[self.album.id]) + "?tab=dups",
                    reverse("find_me", args=[self.album.id]), reverse("settings", args=[self.album.id]),
                    reverse("unlock", args=[self.album.id]), reverse("home")]:
            self.assertEqual(self.c.get(url).status_code, 200, url)
