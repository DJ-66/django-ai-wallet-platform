from django import template

from auctions.event_permissions import can_manage_event

register = template.Library()

register.simple_tag(can_manage_event)
