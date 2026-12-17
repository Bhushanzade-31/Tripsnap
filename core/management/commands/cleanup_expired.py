from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import Album


class Command(BaseCommand):
    help = "Delete expired albums and all their photo files. Run daily (cron)."

    def handle(self, *args, **opts):
        n = 0
        for album in Album.objects.filter(expires_at__lte=timezone.now()):
            album.photos.all().delete()  # triggers file deletion
            album.delete()
            n += 1
        self.stdout.write(f"Deleted {n} expired album(s).")
