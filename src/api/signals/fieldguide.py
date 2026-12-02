from django.db.models.signals import post_delete
from django.dispatch import receiver

from ..models import ExternalImage


@receiver(post_delete, sender=ExternalImage)
def delete_external_image_files(sender, instance, **kwargs):
    # Covers admin deletes, queryset deletes and cascades from a deleted attribute.
    instance.delete_files(save=False)
