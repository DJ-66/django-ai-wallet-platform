from django import template
from businesses.content_localization import localized_field

register = template.Library()
register.filter("business_localized", localized_field)
