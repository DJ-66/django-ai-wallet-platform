from django import template

from auctions.models import AllTagsPromotion
from auctions.services import _get_public_discovery_eligible_posts

register = template.Library()


@register.simple_tag(takes_context=True)
def alltags_owner_state(context, post):
    request = context.get("request")

    if request is None:
        return ""

    user = request.user

    if not user.is_authenticated or user.pk != post.user_id:
        return ""

    if not post.is_public or post.deleted_at is not None:
        return ""

    if not _get_public_discovery_eligible_posts().filter(
        pk=post.pk,
    ).exists():
        return ""

    if AllTagsPromotion.objects.filter(post_id=post.pk).exists():
        return "promoted"

    return "available"
