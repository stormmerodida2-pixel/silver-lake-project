from django import template

from bookings.models import booking_reference

register = template.Library()


@register.filter
def booking_ref(booking_id):
    """`{{ booking_id|booking_ref }}` -> 'SL-0042'. Loaded for every template (see TEMPLATES)."""
    return booking_reference(booking_id)
