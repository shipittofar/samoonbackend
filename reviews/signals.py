"""Drop cached rating breakdowns whenever a review is saved or deleted."""
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from reviews import rating_cache
from reviews.models import Review


@receiver(post_save, sender=Review, dispatch_uid="reviews.rating_cache.saved")
@receiver(post_delete, sender=Review, dispatch_uid="reviews.rating_cache.deleted")
def forget_rating(sender, instance: Review, **kwargs) -> None:
    rating_cache.forget_on_commit(instance.tenant_id)
