from django import template

from auctions.holiday_season import holiday_2026_active

register = template.Library()


@register.simple_tag
def holiday_2026():
    return holiday_2026_active()
