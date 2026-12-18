from django.db import migrations


def forwards(apps, schema_editor):
    AccessKey = apps.get_model('forms', 'AccessKey')
    for key in AccessKey.objects.filter(campaign__isnull=False).select_related('campaign__organisation'):
        key.organisation = key.campaign.organisation
        key.company_name = key.organisation.name
        if not key.is_single_use:
            key.form = None  # shared campaign keys now open all the campaign's forms
        key.save(update_fields=['organisation', 'company_name', 'form'])


class Migration(migrations.Migration):
    dependencies = [('forms', '0023_accesskey_organisation')]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
