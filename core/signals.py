from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Photo


@receiver(post_delete, sender=Photo)
def delete_photo_files(sender, instance, **kwargs):
    for f in (instance.original, instance.thumb, instance.preview):
        try:
            if f:
                f.delete(save=False)
        except Exception:
            pass
