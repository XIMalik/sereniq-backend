from django import forms as django_forms
from django.contrib.admin.options import IncorrectLookupParameters
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import path
from django.contrib import admin, messages
from django.db.models import Count
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from .utils import get_accessible_forms
from .admin_export import CompanyFilter, DepartmentFilter, SubmittedBetweenFilter, excel_response
from .models import (
    Form, Question, QuestionOption, Submission, Answer, AccessKey, Organisation, AssessmentCampaign, Role, FormAudience, department_mismatch, campaign_mismatch,
)


class LockedFormInlineMixin:
    """Questions and options of an EFIOVA form with submissions are read-only."""

    def _locked(self, obj):
        return obj is not None and obj.is_locked

    def has_add_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_delete_permission(request, obj)


class QuestionInline(LockedFormInlineMixin, admin.TabularInline):
    model = Question
    extra = 1
    fields = ['item_number', 'item_code', 'question_text', 'question_type', 'required', 'order', 'dimension', 'construct_key', 'polarity']


class QuestionOptionInline(admin.TabularInline):
    model = QuestionOption
    extra = 1
    fields = ['value', 'score', 'numeric_value', 'is_not_applicable']

    def _locked(self, obj):
        # `obj` here is the Question being edited
        return obj is not None and obj.form.is_locked

    def has_add_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_delete_permission(request, obj)


class FormAudienceInline(admin.TabularInline):
    model = FormAudience
    extra = 0


@admin.register(Form)
class FormAdmin(admin.ModelAdmin):
    list_display = ['title', 'instrument_code', 'version', 'form_type', 'type', 'form_group', 'departments', 'order', 'created_by', 'created_at']
    list_filter = ['form_type', 'type', 'form_group', 'intended_for', 'instrument_code', 'created_at']
    search_fields = ['title', 'description']
    list_editable = ['order']
    inlines = [FormAudienceInline, QuestionInline]
    
    fieldsets = (
        ('Form Information', {
            'fields': ('title', 'description', 'form_type', 'type', 'code', 'form_group', 'allocation_guidance')
        }),
        ('EFIOVA instrument', {
            'fields': ('instrument_code', 'instrument_name', 'version', 'respondent_role', 'scale_type', 'na_option',
                       'is_attributable', 'reference_period', 'instructions', 'privacy_notice'),
            'description': 'Locked once the form has submissions. To change wording or items, create a new Form with a new version.'
        }),
        ('Scoring', {
            'fields': ('min_score', 'max_score')
        }),
        ('Display', {
            'fields': ('order',),
            'description': 'Order within the form type and type combination (e.g., Assessment #1, Assessment #2, etc.)'
        }),
        ('Meta', {
            'fields': ('created_by',),
            'classes': ('collapse',)
        }),
    )
    
    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('audience__role').order_by('form_type', 'type', 'order')

    @admin.display(description='Intended for')
    def departments(self, obj):
        return ', '.join(obj.intended_for_labels) or '-'

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.is_locked:
            return list(Form.FROZEN_FIELDS)
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and obj.is_locked) and super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        locked = [f for f in queryset if f.is_locked]
        if locked:
            self.message_user(request, f'{len(locked)} form(s) have submissions and were not deleted.', messages.ERROR)
            queryset = queryset.exclude(pk__in=[f.pk for f in locked])
        super().delete_queryset(request, queryset)


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ['question_text', 'form', 'item_code', 'question_type', 'required', 'order']
    list_filter = ['question_type', 'required', 'form__form_type', 'form']
    search_fields = ['question_text', 'item_code']
    inlines = [QuestionOptionInline]

    def _locked(self, obj):
        return obj is not None and obj.form.is_locked

    def get_readonly_fields(self, request, obj=None):
        if self._locked(obj):
            return [f.name for f in Question._meta.fields]
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_delete_permission(request, obj)


@admin.register(QuestionOption)
class QuestionOptionAdmin(admin.ModelAdmin):
    list_display = ['value', 'question', 'numeric_value', 'is_not_applicable', 'score']
    list_filter = ['is_not_applicable', 'question__form']
    search_fields = ['value', 'question__question_text']

    def _locked(self, obj):
        return obj is not None and obj.question.form.is_locked

    def get_readonly_fields(self, request, obj=None):
        if self._locked(obj):
            return [f.name for f in QuestionOption._meta.fields]
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not self._locked(obj) and super().has_delete_permission(request, obj)


class AccessKeyFilter(admin.SimpleListFilter):
    """Always visible, unlike a related-only filter, which disappears while no submission has a key."""
    title = 'access key'
    parameter_name = 'access_key__id__exact'

    def lookups(self, request, model_admin):
        keys = AccessKey.objects.filter(submissions__isnull=False).distinct().order_by('company_name', '-created_at')
        return [('none', 'No key recorded'), ('any', 'Any key')] + [(str(k.pk), str(k)) for k in keys]

    def queryset(self, request, queryset):
        value = self.value()
        if value == 'none':
            return queryset.filter(access_key__isnull=True)
        if value == 'any':
            return queryset.filter(access_key__isnull=False)
        if value:
            return queryset.filter(access_key_id=value)
        return queryset


class SubmissionAnswerInline(admin.TabularInline):
    """Every answer of a submission on one page, in question order. Read-only: answers are never edited here."""
    model = Answer
    extra = 0
    can_delete = False
    fields = ['number', 'question_text', 'response', 'numeric_value', 'is_not_applicable']
    readonly_fields = fields
    ordering = ['question__order', 'question__id']
    verbose_name_plural = 'Answers'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('question')

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='#')
    def number(self, obj):
        return obj.question.item_number or obj.question.order

    @admin.display(description='Question')
    def question_text(self, obj):
        return obj.question.question_text

    @admin.display(description='Answer')
    def response(self, obj):
        # white-space keeps the line breaks of long free-text answers
        return format_html('<div style="white-space: pre-wrap; max-width: 60em;">{}</div>', obj.answer_text)


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ['id', 'form', 'company', 'campaign', 'department', 'access_key', 'submitted_by', 'submitted_at',
                    'answer_count', 'raw_score', 'normalized_score']
    list_filter = [SubmittedBetweenFilter, 'submitted_at', CompanyFilter, 'campaign', DepartmentFilter, AccessKeyFilter,
                   'form__instrument_code', 'form__type', 'form__form_type', 'form']
    date_hierarchy = 'submitted_at'
    actions = ['download_excel']
    search_fields = ['form__title', 'access_key__company_name', 'access_key__key']
    readonly_fields = ['submitted_at', 'access_key']
    inlines = [SubmissionAnswerInline]
    list_select_related = ['form', 'campaign', 'access_key']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_answer_count=Count('answers'))

    @admin.display(description='Company', ordering='access_key__company_name')
    def company(self, obj):
        return (obj.access_key.company_name if obj.access_key else None) or '-'

    @admin.display(description='Department', ordering='group_label')
    def department(self, obj):
        return obj.group_label or '-'

    @admin.action(description='Download selected as Excel', permissions=['view'])
    def download_excel(self, request, queryset):
        return excel_response(queryset)

    def get_urls(self):
        export = path('export/', self.admin_site.admin_view(self.export_view), name='forms_submission_export')
        return [export] + super().get_urls()

    def export_view(self, request):
        """Everything the list currently shows (same filters, search and sort order), across all pages."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        try:
            changelist = self.get_changelist_instance(request)
        except IncorrectLookupParameters:
            return redirect('admin:forms_submission_changelist')
        return excel_response(changelist.get_queryset(request))

    @admin.display(description='Answers', ordering='_answer_count')
    def answer_count(self, obj):
        return obj._answer_count

    # EFIOVA submissions are anonymous data: never edited, and never deleted (deleting would unlock the form).
    def has_change_permission(self, request, obj=None):
        return not (obj is not None and obj.form.is_efiova) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and obj.form.is_efiova) and super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        protected = queryset.exclude(form__instrument_code='')
        if protected.exists():
            self.message_user(request, f'{protected.count()} EFIOVA submission(s) were not deleted.', messages.ERROR)
            queryset = queryset.filter(form__instrument_code='')
        super().delete_queryset(request, queryset)


@admin.register(Answer)
class AnswerAdmin(admin.ModelAdmin):
    list_display = ['submission', 'question', 'answer_text', 'numeric_value', 'is_not_applicable', 'score']
    list_filter = ['submission__form__form_type', 'submission__form']
    search_fields = ['answer_text']

    def has_change_permission(self, request, obj=None):
        return not (obj is not None and obj.submission.form.is_efiova) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj is not None and obj.submission.form.is_efiova) and super().has_delete_permission(request, obj)


class AccessKeyAdminForm(django_forms.ModelForm):
    class Meta:
        model = AccessKey
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        campaign, organisation = cleaned.get('campaign'), cleaned.get('organisation')
        forms = list(cleaned.get('forms') or [])
        problem = campaign_mismatch(forms, campaign) or department_mismatch(forms, cleaned.get('department'))
        if problem:
            self.add_error('forms', problem)
        if campaign:
            if organisation and organisation != campaign.organisation:
                self.add_error('organisation', f'This campaign belongs to {campaign.organisation}.')
        elif self.instance.pk is None and not organisation:
            self.add_error('organisation', 'Choose the company, or choose a campaign.')
        return cleaned


@admin.register(AccessKey)
class AccessKeyAdmin(admin.ModelAdmin):
    form = AccessKeyAdminForm
    list_display = ['key', 'company_name', 'department', 'campaign', 'has_pilot_access', 'has_sub_access',
                    'form_count', 'submission_total', 'is_active', 'created_at', 'expires_at']
    filter_horizontal = ['forms']
    list_filter = ['department', 'has_pilot_access', 'has_sub_access', 'is_active', 'organisation', 'campaign', 'created_at']
    search_fields = ['company_name', 'key']
    # used_at is deliberately not shown anywhere: it must not be matchable to a submission timestamp.
    readonly_fields = ['key', 'company_name', 'created_at', 'opens']

    fieldsets = (
        ('Access Key Information', {
            'fields': ('key', 'organisation', 'company_name', 'department', 'is_active'),
            'description': 'The department is also the group label used in reports.'
        }),
        ('Campaign', {
            'fields': ('campaign',),
            'description': 'Choose a campaign and the company and package tier come from it.'
        }),
        ('Forms', {
            'fields': ('forms',),
            'description': 'Pick the forms this key opens. With a campaign, pick from its forms; leave empty for all of them.'
        }),
        ('Without a campaign only', {
            'fields': ('has_pilot_access', 'has_sub_access'),
            'description': 'Used only when no forms are picked: opens every form of the ticked tiers.'
        }),
        ('What this key opens', {
            'fields': ('opens',)
        }),
        ('Timestamps', {
            'fields': ('created_at', 'expires_at')
        }),
    )

    @admin.display(description='Forms')
    def opens(self, obj):
        if not obj.pk:
            return 'Shown after saving.'
        if obj.campaign_id and not obj.campaign.is_open():
            return 'Nothing yet: the campaign is not active or is outside its dates.'
        titles = [(f.title,) for f in get_accessible_forms(obj)['forms'].order_by('order', 'id')]
        return format_html_join(mark_safe('<br>'), '{}', titles) or 'No forms.'

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_submission_total=Count('submissions', distinct=True))

    @admin.display(description='Submissions', ordering='_submission_total')
    def submission_total(self, obj):
        # only submissions that were linked to this key (see Submission.access_key for when that happens)
        if not obj._submission_total:
            return 0
        url = reverse('admin:forms_submission_changelist') + f'?access_key__id__exact={obj.pk}'
        return format_html('<a href="{}">{}</a>', url, obj._submission_total)

    @admin.display(description='Assigned forms')
    def form_count(self, obj):
        if obj.campaign_id:
            return obj.forms.count() or 'all in campaign'
        return obj.forms.count() or 'all (by tier)'


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    """Departments forms are intended for. Add new ones here; deactivate instead of deleting."""
    list_display = ['name', 'slug', 'order', 'is_active', 'form_count', 'created_at']
    list_filter = ['is_active']
    search_fields = ['name', 'slug']
    readonly_fields = ['slug', 'created_at']
    actions = ['activate', 'deactivate']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_form_count=Count('audience', distinct=True))

    @admin.display(description='Forms', ordering='_form_count')
    def form_count(self, obj):
        return obj._form_count

    def has_delete_permission(self, request, obj=None):
        # a department in use can only be deactivated
        return not (obj is not None and (obj.audience.exists() or obj.access_keys.exists())) and super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        in_use = queryset.filter(Q(audience__isnull=False) | Q(access_keys__isnull=False)).distinct()
        if in_use.exists():
            self.message_user(request, f'{in_use.count()} department(s) are used by forms or access keys and were not deleted. Deactivate them instead.', messages.ERROR)
            queryset = queryset.exclude(pk__in=in_use.values('pk'))
        super().delete_queryset(request, queryset)

    @admin.action(description='Activate selected departments')
    def activate(self, request, queryset):
        queryset.update(is_active=True)

    @admin.action(description='Deactivate selected departments')
    def deactivate(self, request, queryset):
        queryset.update(is_active=False)


@admin.register(Organisation)
class OrganisationAdmin(admin.ModelAdmin):
    list_display = ['name', 'created_at']
    search_fields = ['name']


class AccessKeyInlineForm(django_forms.ModelForm):
    def clean(self):
        cleaned = super().clean()
        forms = list(cleaned.get('forms') or [])
        campaign = self.instance.campaign if self.instance.campaign_id else None
        problem = campaign_mismatch(forms, campaign) or department_mismatch(forms, cleaned.get('department'))
        if problem:
            self.add_error('forms', problem)
        return cleaned


class AccessKeyInline(admin.TabularInline):
    """Issue keys for a saved campaign. Existing keys are immutable; deactivate them in the AccessKey admin."""
    model = AccessKey
    form = AccessKeyInlineForm
    extra = 0
    fields = ['key', 'department', 'forms', 'expires_at']
    readonly_fields = ['key']

    def has_add_permission(self, request, obj=None):
        return obj is not None and super().has_add_permission(request, obj)  # campaign must exist first

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == 'forms':
            campaign_id = (request.resolver_match.kwargs or {}).get('object_id')
            kwargs['queryset'] = Form.objects.filter(campaigns__pk=campaign_id) if campaign_id else Form.objects.none()
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class CampaignAdminForm(django_forms.ModelForm):
    class Meta:
        model = AssessmentCampaign
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        tier = cleaned.get('package_tier') or self.instance.package_tier  # read-only once submissions exist
        for form in cleaned.get('forms') or []:
            if form.package_tier != tier:
                self.add_error('forms', f'{form.title} is a {form.package_tier} form but the campaign is {tier}.')
        instance = self.instance
        if instance.pk and instance.submissions.exists():
            if cleaned.get('min_group_size') is not None and cleaned['min_group_size'] < instance.min_group_size:
                self.add_error('min_group_size', 'Cannot be lowered after submissions exist.')
        return cleaned


@admin.register(AssessmentCampaign)
class AssessmentCampaignAdmin(admin.ModelAdmin):
    form = CampaignAdminForm
    list_display = ['name', 'organisation', 'package_tier', 'status', 'start_date', 'end_date', 'min_group_size', 'total_submissions']
    list_filter = ['package_tier', 'status', 'organisation']
    search_fields = ['name', 'organisation__name']
    filter_horizontal = ['forms']
    readonly_fields = ['submission_counts', 'created_at']
    inlines = [AccessKeyInline]

    fieldsets = (
        (None, {'fields': ('organisation', 'name', 'package_tier', 'status', 'forms')}),
        ('Schedule', {'fields': ('start_date', 'end_date')}),
        ('Privacy', {
            'fields': ('min_group_size',),
            'description': 'Each key\'s department is its group in reports. '
                           'Groups with fewer responses than this are suppressed.',
        }),
        ('Source', {'fields': ('pilot_request', 'created_by'), 'classes': ('collapse',)}),
        ('Submissions', {'fields': ('submission_counts', 'created_at')}),
    )

    @admin.display(description='Submissions')
    def total_submissions(self, obj):
        return obj.submissions.count()

    @admin.display(description='Submissions per form and group (counts only)')
    def submission_counts(self, obj):
        if not obj.pk:
            return '-'
        rows = (obj.submissions.values_list('form__instrument_code', 'form__version', 'group_label')
                .annotate(n=Count('id')).order_by('form__instrument_code', 'group_label'))
        if not rows:
            return 'No submissions yet.'
        return format_html_join(
            mark_safe('<br>'), '{} v{} / {}: {}',
            ((code, version, label or '(unassigned)', n) for code, version, label, n in rows))

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None and obj.submissions.exists():
            fields.append('package_tier')
        return fields

    def save_formset(self, request, form, formset, change):
        if formset.model is not AccessKey:
            return super().save_formset(request, form, formset, change)
        campaign = form.instance
        for key in formset.save(commit=False):
            key.campaign = campaign
            key.is_single_use = True
            key.company_name = campaign.organisation.name
            key.has_pilot_access = campaign.package_tier == 'pilot'
            key.has_sub_access = campaign.package_tier == 'full'
            key.save()
        formset.save_m2m()
