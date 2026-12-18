from django.db import models
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.utils import timezone
import uuid
from datetime import datetime

from django.utils.text import slugify


class FormLockedError(ValidationError):
    """Raised when an attempt is made to change an EFIOVA form that already has submissions."""


class Organisation(models.Model):
    name = models.CharField(max_length=255, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['name']


class Role(models.Model):
    """A department that forms are intended for. Edit or add them in the admin; deactivate rather than delete."""
    name = models.CharField(max_length=100, unique=True)
    # Stable identifier used by the API and fixtures. Set once on creation, so renaming never changes it.
    slug = models.SlugField(max_length=120, unique=True, editable=False)
    order = models.PositiveIntegerField(default=100, help_text='Position in the intended_for list.')
    is_active = models.BooleanField(
        default=True,
        help_text='Untick to stop offering this department without removing it from forms that already use it.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'name']
        verbose_name = 'department'

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name)[:110] or 'role'
            slug, n = base, 2
            while Role.objects.filter(slug=slug).exists():
                slug, n = f'{base}-{n}', n + 1
            self.slug = slug
        super().save(*args, **kwargs)


class Form(models.Model):
    FORM_TYPES = [
        ('assessment', 'Assessment'),
        ('survey', 'Survey'),
        ('feedback', 'Feedback'),
        ('pulse', 'Pulse'),  # Added pulse type
    ]

    TYPE_CHOICES = [
        ('pilot', 'Pilot'),
        ('sub', 'Subscription'),
    ]

    INSTRUMENT_CHOICES = [
        ('EPA', 'Operating Conditions Pulse'),
        ('WDAI', 'Work Demand Assessment'),
        ('OCEI', 'Operating Capacity Assessment'),
        ('CRI', 'Operating Culture Risk Assessment'),
        ('CPDA', 'Capacity-Performance Dynamics Assessment'),
        ('EILL', 'Executive Operating System Assessment'),
        ('ESS', 'Workforce Connection Survey'),
        ('EILL-LAB-A', 'EILL Scenario Lab A'),
        ('EILL-LAB-B', 'EILL Scenario Lab B'),
    ]

    RESPONDENT_ROLE_CHOICES = [
        ('employee', 'Employee'),
        ('visibility_staff', 'Employees or managers with visibility'),
        ('process_owner', 'Process owner / operations lead'),
        ('executive', 'Executive / senior operating leader'),
        ('invited_employee', 'Invited employee'),
    ]

    FORM_GROUP_CHOICES = [
        ('employees', 'Employees'),
        ('visibility_staff', 'Employees or managers with visibility'),
        ('process_owners', 'Process owners / operations leads'),
        ('executives', 'Executives / senior operating leaders'),
        ('invited_employees', 'Invited employees'),
    ]

    SCALE_CHOICES = [
        ('agreement', 'Agreement'),
        ('frequency', 'Frequency'),
        ('open_text', 'Open text (not scored)'),
    ]

    NA_OPTION_CHOICES = [
        ('none', 'None'),
        ('NE', 'Not enough experience'),
        ('NV', 'Not enough visibility'),
        ('NDV', 'Not enough data/visibility'),
    ]

    # Fields that define what a respondent sees; frozen once an EFIOVA form has submissions.
    FROZEN_FIELDS = [
        'title', 'description', 'type', 'instrument_code', 'instrument_name', 'version',
        'respondent_role', 'reference_period', 'instructions', 'privacy_notice',
        'scale_type', 'na_option', 'is_attributable',
    ]

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    form_type = models.CharField(max_length=20, choices=FORM_TYPES, default='survey')
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default='sub')
    code = models.CharField(max_length=50, null=True, blank=True)
    min_score = models.IntegerField(default=0)
    max_score = models.IntegerField(default=100)
    order = models.PositiveIntegerField(default=1, help_text='Display order within form type (1, 2, 3, etc.)')
    # SET_NULL, not CASCADE: deleting a user must never delete the forms they created.
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='forms')
    created_at = models.DateTimeField(auto_now_add=True)

    # EFIOVA instrument metadata. Package tier is derived from `type` (sub = full), see package_tier.
    instrument_code = models.CharField(max_length=10, choices=INSTRUMENT_CHOICES, blank=True, default='')
    instrument_name = models.CharField(max_length=255, blank=True)
    version = models.CharField(max_length=20, blank=True)
    respondent_role = models.CharField(max_length=20, choices=RESPONDENT_ROLE_CHOICES, blank=True)
    # Who should answer this form. Used to bundle forms for an access key; not part of the frozen instrument wording.
    form_group = models.CharField(max_length=30, choices=FORM_GROUP_CHOICES, blank=True, db_index=True)
    # Which departments this form is for, each with an optional condition (FormAudience).
    # allocation_guidance is the guide's wording. Both are descriptive, so neither is frozen.
    intended_for = models.ManyToManyField('Role', through='FormAudience', blank=True, related_name='forms')
    allocation_guidance = models.TextField(blank=True)
    reference_period = models.TextField(blank=True)
    instructions = models.TextField(blank=True)
    privacy_notice = models.TextField(blank=True)
    scale_type = models.CharField(max_length=20, choices=SCALE_CHOICES, blank=True)
    na_option = models.CharField(max_length=10, choices=NA_OPTION_CHOICES, default='none')
    is_attributable = models.BooleanField(
        default=False,
        help_text='True where the respondent pool is too small to be anonymous (CPDA, EILL).',
    )

    def __str__(self):
        return self.title

    @property
    def is_efiova(self):
        return bool(self.instrument_code)

    @property
    def package_tier(self):
        return 'full' if self.type == 'sub' else 'pilot'

    def has_submissions(self):
        return self.pk is not None and self.submissions.exists()

    @property
    def is_locked(self):
        """EFIOVA forms with submissions are immutable; changes need a new version."""
        return self.is_efiova and self.has_submissions()

    def labels_for(self, department_id=None):
        """intended_for as the APIs return it, narrowed to one department when the access key has one."""
        rows = sorted(self.audience.all(), key=lambda a: (a.role.order, a.role.name))
        return [a.label for a in rows if department_id is None or a.role_id == department_id]

    @property
    def intended_for_labels(self):
        """e.g. ['HR (process-linked)', 'Operations']."""
        return self.labels_for()

    def save(self, *args, **kwargs):
        if self.pk and self.is_locked:
            original = Form.objects.get(pk=self.pk)
            changed = [f for f in self.FROZEN_FIELDS if getattr(original, f) != getattr(self, f)]
            if changed:
                raise FormLockedError(
                    f'Form "{original}" has submissions; {", ".join(changed)} cannot change. '
                    'Create a new Form with a new version instead.'
                )
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['form_type', 'type', 'order', '-created_at']
        unique_together = ['form_type', 'type', 'order']  # Ensures unique order within each form type and type combination
        constraints = [
            models.UniqueConstraint(
                fields=['instrument_code', 'version', 'type'],
                condition=~models.Q(instrument_code=''),
                name='unique_instrument_version_tier',
            ),
        ]


class Question(models.Model):
    QUESTION_TYPES = [
        ('text', 'Text'),
        ('long_text', 'Long Text'),
        ('email', 'Email'),
        ('number', 'Number'),
        ('select', 'Select'),
        ('likert', 'Likert Scale'),
    ]

    POLARITY_CHOICES = [
        ('positive', 'Positive (agreeing / lower frequency is healthy)'),
        ('negative', 'Negative (higher response means more risk)'),
    ]

    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name='questions')
    question_text = models.TextField()
    question_type = models.CharField(max_length=20, choices=QUESTION_TYPES)
    required = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    reverse_scored = models.BooleanField(default=False)
    min_value = models.IntegerField(null=True, blank=True)
    max_value = models.IntegerField(null=True, blank=True)

    # EFIOVA item metadata
    item_number = models.PositiveIntegerField(null=True, blank=True)
    item_code = models.CharField(max_length=20, blank=True, help_text='e.g. EPA-F-03 (F = full, P = pilot)')
    dimension = models.SlugField(max_length=50, blank=True)
    construct_key = models.CharField(
        max_length=20, blank=True,
        help_text='Full-version item code shared by a pilot item and its full equivalent.',
    )
    polarity = models.CharField(max_length=10, choices=POLARITY_CHOICES, blank=True)

    def __str__(self):
        return f"{self.form.title} - {self.question_text[:50]}"

    def save(self, *args, **kwargs):
        _assert_form_unlocked(self.form)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['order']

class QuestionOption(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name='options')
    value = models.CharField(max_length=255)
    score = models.IntegerField(default=0)
    # Numeric value 1-5 for EFIOVA scales; NULL for the "not applicable" option.
    numeric_value = models.PositiveSmallIntegerField(null=True, blank=True)
    is_not_applicable = models.BooleanField(default=False)

    def __str__(self):
        return self.value

    def save(self, *args, **kwargs):
        _assert_form_unlocked(self.question.form)
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(numeric_value__isnull=True) | models.Q(numeric_value__gte=1, numeric_value__lte=5),
                name='option_numeric_value_1_5',
            ),
            models.CheckConstraint(
                condition=~models.Q(is_not_applicable=True, numeric_value__isnull=False),
                name='option_na_has_no_numeric_value',
            ),
        ]

class AssessmentCampaign(models.Model):
    """One run of EFIOVA instruments for one client organisation."""
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('active', 'Active'),
        ('closed', 'Closed'),
    ]
    TIER_CHOICES = [
        ('full', 'Full'),
        ('pilot', 'Pilot'),
    ]

    organisation = models.ForeignKey(Organisation, on_delete=models.PROTECT, related_name='campaigns')
    name = models.CharField(max_length=255)
    package_tier = models.CharField(max_length=10, choices=TIER_CHOICES)
    forms = models.ManyToManyField(Form, related_name='campaigns', blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='draft')
    min_group_size = models.PositiveIntegerField(default=5, validators=[MinValueValidator(2)])
    group_labels = models.JSONField(
        default=list, blank=True,
        help_text='Allowed team / function / process-group labels for this campaign.',
    )
    pilot_request = models.ForeignKey(
        'services.PilotRequest', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='assessment_campaigns',
        help_text='Optional reference to the originating pilot request (read-only use).',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='assessment_campaigns',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.organisation} - {self.name}"

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({'end_date': 'End date cannot be before start date.'})
        if not isinstance(self.group_labels, list) or not all(isinstance(g, str) and g.strip() for g in self.group_labels):
            raise ValidationError({'group_labels': 'Must be a list of non-empty strings.'})
        if len(set(self.group_labels)) != len(self.group_labels):
            raise ValidationError({'group_labels': 'Group labels must be unique.'})

    def is_open(self, today=None):
        """Whether respondents may currently submit against this campaign."""
        if self.status != 'active':
            return False
        today = today or timezone.localdate()
        if self.start_date and today < self.start_date:
            return False
        if self.end_date and today > self.end_date:
            return False
        return True

    class Meta:
        ordering = ['-created_at']

def forms_for_department(queryset, department):
    """Drop forms that list departments but not this one. Forms that list none are not restricted."""
    listed = FormAudience.objects.values('form_id')
    matching = FormAudience.objects.filter(role=department).values('form_id')
    return queryset.exclude(pk__in=listed.exclude(form_id__in=matching))


def department_mismatch(forms, department):
    """An error message naming the forms that don't apply to the department, or None."""
    if not department or not forms:
        return None
    ids = [f.pk for f in forms]
    allowed = set(forms_for_department(Form.objects.filter(pk__in=ids), department).values_list('pk', flat=True))
    bad = sorted(f.title for f in forms if f.pk not in allowed)
    return f'Not applicable to {department.name}: {", ".join(bad)}.' if bad else None


def campaign_mismatch(forms, campaign):
    """An error message naming the forms that are not part of the campaign, or None."""
    if not campaign or not forms:
        return None
    allowed = set(campaign.forms.values_list('pk', flat=True))
    bad = sorted(f.title for f in forms if f.pk not in allowed)
    return f'Not part of the campaign "{campaign.name}": {", ".join(bad)}.' if bad else None


class AccessKey(models.Model):
    key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    has_pilot_access = models.BooleanField(default=True)
    has_sub_access = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    company_name = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(blank=True, null=True)

    # EFIOVA campaign keys. All null/blank/False for legacy keys.
    campaign = models.ForeignKey(AssessmentCampaign, on_delete=models.CASCADE, null=True, blank=True, related_name='access_keys')
    form = models.ForeignKey(Form, on_delete=models.CASCADE, null=True, blank=True, related_name='access_keys')
    group_label = models.CharField(max_length=100, blank=True)
    # Custom set of forms this key opens. Empty = legacy behaviour (all forms of the tier flags above).
    forms = models.ManyToManyField(Form, blank=True, related_name='assigned_keys')
    is_single_use = models.BooleanField(default=False)
    # The company the key was issued to. company_name is copied from it (older keys only have the typed name).
    organisation = models.ForeignKey(Organisation, on_delete=models.PROTECT, null=True, blank=True, related_name='access_keys')
    # The one department this key is for. Narrows intended_for and hides forms that don't apply to it.
    department = models.ForeignKey('Role', on_delete=models.PROTECT, null=True, blank=True, related_name='access_keys')
    # Deliberately never linked to a Submission. For non-attributable forms it is set to midnight
    # of the day of use so it cannot be matched to a submission timestamp.
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.company_name or 'Anonymous'} - {str(self.key)[:8]}..."

    def clean(self):
        super().clean()
        if self.department_id and self.form_id:
            problem = department_mismatch([self.form], self.department)
            if problem:
                raise ValidationError({'form': problem})
        if self.campaign_id:
            # form is optional: blank means every form in the campaign
            if self.form_id and not self.campaign.forms.filter(pk=self.form_id).exists():
                raise ValidationError({'form': 'This form is not part of the campaign.'})
            if self.group_label and not self.department_id and self.group_label not in self.campaign.group_labels:
                raise ValidationError({'group_label': 'Not one of the campaign\'s group labels.'})

    def sync_from_links(self):
        """Company and tier trickle down from the campaign; the group label is the department."""
        if self.campaign_id:
            self.organisation = self.campaign.organisation
            self.has_pilot_access = self.campaign.package_tier == 'pilot'
            self.has_sub_access = self.campaign.package_tier == 'full'
        if self.organisation_id:
            self.company_name = self.organisation.name
        if self.department_id:
            self.group_label = self.department.name

    def save(self, *args, **kwargs):
        if not kwargs.get('update_fields'):
            self.sync_from_links()
        super().save(*args, **kwargs)

    def is_valid(self):
        """Check if the access key is valid and not expired"""
        if not self.is_active:
            return False
        if self.expires_at and self.expires_at < timezone.now():
            return False
        if self.is_single_use and self.used_at:
            return False
        return True

    class Meta:
        ordering = ['-created_at']

class Submission(models.Model):
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name='submissions')
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='submissions')
    submitted_at = models.DateTimeField(auto_now_add=True)
    raw_score = models.FloatField(null=True, blank=True)
    normalized_score = models.FloatField(null=True, blank=True)
    category = models.CharField(max_length=100, blank=True)

    # EFIOVA fields. There is intentionally no IP or user-agent field on this model.
    # access_key is set only where it cannot identify an individual respondent: a shared (reusable) key, or any
    # key on an attributable form. A single-use key on an anonymous instrument is never recorded. Admin-only.
    access_key = models.ForeignKey(AccessKey, on_delete=models.SET_NULL, null=True, blank=True, related_name='submissions')
    campaign = models.ForeignKey(AssessmentCampaign, on_delete=models.PROTECT, null=True, blank=True, related_name='submissions')
    group_label = models.CharField(max_length=100, blank=True)
    process_name = models.CharField(max_length=255, blank=True, help_text='CPDA only.')
    consent_acknowledged = models.BooleanField(default=False)

    def __str__(self):
        return f"Submission for {self.form.title} at {self.submitted_at}"

    @property
    def is_anonymous_instrument(self):
        return self.form.is_efiova and not self.form.is_attributable

    def clean(self):
        super().clean()
        if self.process_name and self.form.instrument_code != 'CPDA':
            raise ValidationError({'process_name': 'Only CPDA submissions carry a process name.'})
        if self.campaign_id:
            if self.group_label and self.group_label not in self.campaign.group_labels:
                raise ValidationError({'group_label': 'Not one of the campaign\'s group labels.'})
            if not self.campaign.forms.filter(pk=self.form_id).exists():
                raise ValidationError({'form': 'This form is not part of the campaign.'})

    def save(self, *args, **kwargs):
        anonymous = self.is_anonymous_instrument
        if anonymous:
            self.submitted_by = None
        super().save(*args, **kwargs)
        if anonymous and self.submitted_at:
            # Coarsen to the day so a submission cannot be matched to an access key by timing.
            day = self.submitted_at.replace(hour=0, minute=0, second=0, microsecond=0)
            if self.submitted_at != day:
                type(self).objects.filter(pk=self.pk).update(submitted_at=day)
                self.submitted_at = day

    class Meta:
        ordering = ['-submitted_at']

class Answer(models.Model):
    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name='answers')
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name='answers')
    answer_text = models.TextField()
    score = models.FloatField(null=True, blank=True)
    # Raw numeric response (1-5) or the N/A flag; EFIOVA scoring reads only these, never answer_text.
    numeric_value = models.PositiveSmallIntegerField(null=True, blank=True)
    is_not_applicable = models.BooleanField(default=False)

    def __str__(self):
        return f"Answer to {self.question.question_text[:30]}"

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(numeric_value__isnull=True) | models.Q(numeric_value__gte=1, numeric_value__lte=5),
                name='answer_numeric_value_1_5',
            ),
            models.CheckConstraint(
                condition=~models.Q(is_not_applicable=True, numeric_value__isnull=False),
                name='answer_na_has_no_numeric_value',
            ),
        ]

def _assert_form_unlocked(form):
    if form.is_locked:
        raise FormLockedError(
            f'Form "{form}" has submissions; its questions and options cannot change. '
            'Create a new Form with a new version instead.'
        )

class FormAudience(models.Model):
    """One department a form is intended for, with the condition under which it applies (blank = no condition)."""
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name='audience')
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name='audience', verbose_name='department')
    condition = models.CharField(max_length=100, blank=True, help_text='e.g. "process-linked" or "exec only".')

    class Meta:
        ordering = ['role__order', 'role__name']
        constraints = [models.UniqueConstraint(fields=['form', 'role'], name='unique_form_department')]
        verbose_name = 'intended for'
        verbose_name_plural = 'intended for'

    def __str__(self):
        return self.label

    @property
    def label(self):
        return f'{self.role.name} ({self.condition})' if self.condition else self.role.name


@receiver(pre_delete, sender=Role)
def _block_role_delete_while_in_use(sender, instance, **kwargs):
    if instance.audience.exists() or instance.access_keys.exists():
        raise ValidationError(f'Department "{instance}" is used by forms or access keys. Deactivate it instead.')


@receiver(pre_delete, sender=Form)
def _block_locked_form_delete(sender, instance, **kwargs):
    _assert_form_unlocked(instance)

@receiver(pre_delete, sender=Question)
def _block_locked_question_delete(sender, instance, **kwargs):
    _assert_form_unlocked(instance.form)

@receiver(pre_delete, sender=QuestionOption)
def _block_locked_option_delete(sender, instance, **kwargs):
    _assert_form_unlocked(instance.question.form)
