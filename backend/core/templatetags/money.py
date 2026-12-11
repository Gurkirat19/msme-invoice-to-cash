from django import template

from core.services import compact_inr, indian_format

register = template.Library()
register.filter("inr", lambda v: f"₹{indian_format(v)}")
register.filter("inr_compact", compact_inr)
