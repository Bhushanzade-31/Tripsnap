# TripSnap – shared trip photo album (Django)

Friends open one invite link, upload photos from their own phones at original quality, and the server sorts them
by **person (face)**, finds **duplicates**, and lets each friend **find their own photos with a selfie**.
Joining an album and downloading original photos both require the album **passkey**.
<img width="1895" height="862" alt="image" src="https://github.com/user-attachments/assets/df219205-c64b-46c4-a2af-069f89bb6f14" />

## Run locally (2 minutes)
```bash
python -m venv venv && source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver 0.0.0.0:8000
```
Open http://localhost:8000, create an album, copy the invite link and open it in another browser/phone
(same Wi-Fi: use http://YOUR-PC-IP:8000/...).

### Turn on real face recognition (optional, CPU is fine)
```bash
pip install -r requirements-faces.txt     # InsightFace + onnxruntime
```
The first face job downloads the model (~280 MB, `FACE_MODEL=buffalo_s` for a smaller one). Without it the app still
works: uploads, thumbnails, dates, duplicates, passkey downloads. People / Find-my-photos just stay empty.

### Tests
`python manage.py test` (covers privacy gate, lockout, GPS stripping, duplicates, clustering and selfie search).

## How it works
| Feature | Implementation (`core/services.py`) |
|---|---|
| Invite | Random `invite_code` URL; owner can reset it. Joining requires a name and album passkey; album pages need a joined session. |
| Upload | Browser sends files 3 at a time with progress + retry; originals stored untouched. |
| Processing | Background thread: thumbnail, 1600px preview, EXIF date, perceptual hash, face detection. |
| Exact duplicates | SHA-256 of file. Similar/re-saved: pHash Hamming distance <= 5. Never auto-deleted. |
| People | InsightFace embeddings; each new face joins its nearest person (cosine >= 0.45) or starts a new one. Rename / merge / "This is me". |
| Find my photos | Selfie embedding vs album faces (selfie is never saved). |
| Download | Passkey (hashed) -> 10-minute session token -> single file or ZIP (all / person / mine). 5 wrong tries = 15 min lockout. |
| Privacy | Private media (served only by views that check membership), face opt-in, delete-my-face-data, GPS stripped from downloaded JPEGs, album expiry (`python manage.py cleanup_expired` daily), `noindex`. |

## Deploy
Docker: `docker build -t tripsnap . && docker run -p 8000:8000 -e SECRET_KEY=change-me -e ALLOWED_HOSTS=yourdomain.com -e CSRF_TRUSTED_ORIGINS=https://yourdomain.com -v tripsnap-data:/app/media tripsnap`
(Also mount a volume for `db.sqlite3`, or move to PostgreSQL.) Always use HTTPS. Set `DEBUG=0`.

## Known limits of this v1 (honest list)
- Photos only (no video). HEIC works through `pillow-heif`, but GPS is only stripped from JPEG downloads.
- Passkey is one shared code per album. Per-person PINs or WebAuthn passkeys are the next upgrade.
- Members are identified by browser session: a friend on a new device joins again as a new member.
- Jobs run in one in-process thread and the cache is in-memory. For bigger groups or several servers, use Celery + Redis,
  PostgreSQL (+ pgvector) and S3/R2 storage (`django-storages`).
- Face matching is NN-threshold clustering: use Merge when one person is split in two. Tune `FACE_MATCH_THRESHOLD`.
- Local storage only; the face model code path was not run in my test environment (tests use synthetic embeddings).
- Face data is biometric: keep the consent screens, and get proper legal review (India DPDP Act) before a public launch.
