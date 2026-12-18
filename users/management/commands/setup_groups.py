from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

VIEW = ('view',)
EDIT = ('view', 'add', 'change')
MANAGE = ('view', 'add', 'change', 'delete')

# Group name -> {"app_label.model": actions}. These govern the Django admin only; the API uses User.role.
# No group may manage groups or permissions: those stay with superusers.
GROUPS = {
    'Assessment Content Editors': {
        'forms.form': EDIT,
        'forms.role': EDIT,
        'forms.formaudience': MANAGE,
        'forms.question': MANAGE,
        'forms.questionoption': MANAGE,
    },
    'Campaign Managers': {
        'forms.organisation': EDIT,
        'forms.assessmentcampaign': EDIT,
        'forms.accesskey': EDIT,
        'forms.form': VIEW,
        'services.pilotrequest': VIEW,
    },
    'Access Key Managers': {
        'forms.accesskey': EDIT,
        'forms.organisation': VIEW,
        'forms.assessmentcampaign': VIEW,
        'forms.form': VIEW,
    },
    # Sees individual raw answers, including free text. Give to as few people as possible.
    'Response Reviewers': {
        'forms.submission': VIEW,
        'forms.answer': VIEW,
        'forms.form': VIEW,
        'forms.question': VIEW,
    },
    'Booking Coordinators': {
        'services.booking': EDIT,
        'services.individualbooking': EDIT,
        'services.employeebooking': EDIT,
        'services.workplacegovernancebooking': EDIT,
        'services.service': VIEW,
    },
    'Service Catalogue Managers': {
        'services.service': MANAGE,
    },
    'Sales and Enquiries': {
        'services.pilotrequest': ('view', 'change'),
        'services.contactformsubmission': ('view', 'change'),
    },
    # Limited to non-staff accounts by users.admin.UserAdmin.
    'User Support': {
        'users.user': EDIT,
    },
    'Auditors': {
        'admin.logentry': VIEW,
        'users.user': VIEW,
    },
    # Reference data only: no personal data, responses or access keys.
    'Read Only': {
        'forms.form': VIEW,
        'forms.question': VIEW,
        'forms.questionoption': VIEW,
        'services.service': VIEW,
    },
}


class Command(BaseCommand):
    help = 'Creates or resets the admin user groups and their permissions. Safe to run repeatedly; assigns no users.'

    def handle(self, *args, **options):
        with transaction.atomic():
            for name, models in GROUPS.items():
                permissions = []
                for label, actions in models.items():
                    app_label, model = label.split('.')
                    for action in actions:
                        try:
                            permissions.append(Permission.objects.get(
                                content_type__app_label=app_label, content_type__model=model,
                                codename=f'{action}_{model}'))
                        except Permission.DoesNotExist:
                            raise CommandError(f'No permission {action}_{model}. Run migrate first.')
                group, created = Group.objects.get_or_create(name=name)
                group.permissions.set(permissions)  # exact set: edits made by hand are reverted
                self.stdout.write(f'  {"created" if created else "reset  "} {name} ({len(permissions)} permissions)')
