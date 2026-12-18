import forms.roles
from django.db import migrations, models


class Migration(migrations.Migration):
    """The guide text added in 0016 moves to allocation_guidance (kept as is); intended_for becomes a list of roles."""

    dependencies = [
        ('forms', '0016_form_intended_for'),
    ]

    operations = [
        migrations.RenameField(
            model_name='form',
            old_name='intended_for',
            new_name='allocation_guidance',
        ),
        migrations.AddField(
            model_name='form',
            name='intended_for',
            field=models.JSONField(blank=True, default=list, validators=[forms.roles.validate_roles]),
        ),
    ]
