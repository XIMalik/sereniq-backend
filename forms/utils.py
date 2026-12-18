from .models import AccessKey
from datetime import datetime, timedelta
from django.utils import timezone
import uuid


def generate_access_key(company_name=None, has_pilot_access=True, has_sub_access=False, expires_in_days=None, forms=None, department=None, organisation=None):
    """
    Generate a new access key
    
    Args:
        company_name (str, optional): Name of the company
        has_pilot_access (bool): Whether key has pilot access (default: True)
        has_sub_access (bool): Whether key has subscription access (default: False)
        expires_in_days (int, optional): Number of days until expiry
        forms (iterable of Form, optional): Forms the key opens. Empty = all forms of the tier flags.
        department (Role, optional): The one department the key is for.
    
    Returns:
        AccessKey: The created access key object
    """
    expires_at = None
    if expires_in_days:
        expires_at = timezone.now() + timedelta(days=expires_in_days)
    
    access_key = AccessKey.objects.create(
        company_name=company_name,
        has_pilot_access=has_pilot_access,
        has_sub_access=has_sub_access,
        expires_at=expires_at,
        department=department,
        organisation=organisation,
    )
    if forms:
        access_key.forms.set(forms)

    return access_key


def resolve_forms(form_ids=None, form_groups=None, form_type=None):
    """
    Turn the forms requested for a key into Form objects.
    form_ids: explicit ids. form_groups: every form in those groups (optionally only of form_type pilot/sub).
    Raises ValueError listing anything that doesn't exist.
    """
    from .models import Form
    found = {}
    form_ids = form_ids or []
    if form_ids:
        forms = Form.objects.filter(pk__in=form_ids)
        missing = set(form_ids) - {f.pk for f in forms}
        if missing:
            raise ValueError(f'Unknown form id(s): {sorted(missing)}')
        found.update({f.pk: f for f in forms})
    form_groups = form_groups or []
    if form_groups:
        valid = {c for c, _ in Form.FORM_GROUP_CHOICES}
        bad = set(form_groups) - valid
        if bad:
            raise ValueError(f'Unknown form group(s): {sorted(bad)}')
        qs = Form.objects.filter(form_group__in=form_groups)
        if form_type:
            qs = qs.filter(type=form_type)
        found.update({f.pk: f for f in qs})
    return list(found.values())


def resolve_organisation(value):
    from .models import Organisation
    if not value:
        return None
    organisation = Organisation.objects.filter(pk=value).first() if str(value).isdigit() else None
    if organisation is None:
        raise ValueError(f'Unknown organisation: {value}')
    return organisation


def resolve_key_request(data):
    """
    (forms, department) asked for when creating a key: form_ids / form_groups / form_type, and department (a slug).
    Raises ValueError for anything unknown, or a form that doesn't apply to the department.
    """
    from .models import Role, department_mismatch
    forms = resolve_forms(data.get('form_ids'), data.get('form_groups'), data.get('form_type'))
    department = None
    slug = data.get('department')
    if slug:
        department = Role.objects.filter(slug=slug, is_active=True).first()
        if department is None:
            raise ValueError(f'Unknown department: {slug}')
    problem = department_mismatch(forms, department)
    if problem:
        raise ValueError(problem)
    return forms, department


def validate_access_key(key_string):
    """
    Validate an access key string
    
    Args:
        key_string (str): The access key string to validate
    
    Returns:
        AccessKey or None: The access key object if valid, None otherwise
    """
    try:
        # Convert string to UUID
        key_uuid = uuid.UUID(key_string)
        access_key = AccessKey.objects.get(key=key_uuid)
        
        if access_key.is_valid():
            return access_key
        return None
    except (ValueError, AccessKey.DoesNotExist):
        return None


def get_accessible_forms(access_key=None):
    """
    Get forms accessible based on access key
    
    Args:
        access_key (AccessKey, optional): The access key object
    
    Returns:
        dict: Dictionary with accessible form types and queryset
    """
    from .models import Form
    
    if not access_key:
        # No key provided - no access to any forms
        return {
            'forms': Form.objects.none(),
            'has_pilot_access': False,
            'has_sub_access': False
        }
    
    info = _tier_or_assigned_forms(access_key)
    if access_key.department_id:
        from .models import forms_for_department
        info['forms'] = forms_for_department(info['forms'], access_key.department)
    return info


def _tier_or_assigned_forms(access_key):
    from .models import Form
    if access_key.campaign_id:
        # The key's chosen forms (all of the campaign's if none were chosen), and only while the campaign is open.
        campaign = access_key.campaign
        forms = Form.objects.filter(campaigns=campaign) if campaign.is_open() else Form.objects.none()
        if access_key.forms.exists():
            forms = forms.filter(pk__in=access_key.forms.values('pk'))
        if access_key.form_id:
            forms = forms.filter(pk=access_key.form_id)
        return {'forms': forms, 'has_pilot_access': True, 'has_sub_access': True, 'explicit': True}

    if access_key.forms.exists():
        # Key was issued for a custom set of forms: those forms only, whatever their tier
        return {
            'forms': Form.objects.filter(assigned_keys=access_key),
            'has_pilot_access': True,
            'has_sub_access': True,
            'explicit': True,
        }

    if access_key.has_sub_access:
        # Full access - all forms
        return {
            'forms': Form.objects.all(),
            'has_pilot_access': access_key.has_pilot_access,
            'has_sub_access': True
        }
    elif access_key.has_pilot_access:
        # Only pilot access
        return {
            'forms': Form.objects.filter(type='pilot'),
            'has_pilot_access': True,
            'has_sub_access': False
        }
    else:
        # No access
        return {
            'forms': Form.objects.none(),
            'has_pilot_access': False,
            'has_sub_access': False
        }