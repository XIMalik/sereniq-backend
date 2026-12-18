"""
Roles are now database rows (forms.Role), managed in the admin. Nothing is defined here any more; the starting data
lives in migration 0018. This module only keeps validate_roles, which migration 0017 refers to.
"""
from django.core.exceptions import ValidationError


def validate_roles(value):  # pragma: no cover - historical, used by migration 0017
    if not isinstance(value, list):
        raise ValidationError('Must be a list of roles.')
