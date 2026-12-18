from django.db import migrations, models
import django.db.models.deletion

# The one role each instrument is intended for, from the guide's "Final allocation rule" (items 30-36):
# EPA/WDAI/OCEI/ESS are employee instruments, CPDA is for process owners, EILL for C-suite executives.
# CRI ("selected employees and leaders") is employees first, as the guide lists them.
BY_INSTRUMENT = {
    'EPA': 'employee', 'WDAI': 'employee', 'OCEI': 'employee', 'CRI': 'employee', 'ESS': 'employee',
    'CPDA': 'process-owner',
    'EILL': 'c-suite-executive', 'EILL-LAB-A': 'c-suite-executive', 'EILL-LAB-B': 'c-suite-executive',
}


def assign_roles(apps, schema_editor):
    Role = apps.get_model('forms', 'Role')
    Form = apps.get_model('forms', 'Form')
    roles = {r.slug: r for r in Role.objects.filter(slug__in=set(BY_INSTRUMENT.values()))}
    for form in Form.objects.exclude(instrument_code=''):
        slug = BY_INSTRUMENT.get(form.instrument_code)
        if slug in roles and form.intended_for_id is None:
            form.intended_for = roles[slug]
            form.save(update_fields=['intended_for'])


class Migration(migrations.Migration):
    """The detailed role list (0018) moves to eligible_roles; intended_for becomes ONE of those roles."""

    dependencies = [
        ('forms', '0018_role_model'),
    ]

    operations = [
        migrations.RenameField(model_name='form', old_name='intended_for', new_name='eligible_roles'),
        migrations.AddField(
            model_name='form',
            name='intended_for',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='intended_forms', to='forms.role'),
        ),
        migrations.RunPython(assign_roles, migrations.RunPython.noop),
    ]
