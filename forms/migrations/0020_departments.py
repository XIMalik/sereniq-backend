from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('forms', '0019_intended_for_single_role')]

    operations = [
        migrations.RemoveField(model_name='form', name='eligible_roles'),
        migrations.RemoveField(model_name='form', name='intended_for'),
        migrations.AlterModelOptions(name='role', options={'ordering': ['order', 'name'], 'verbose_name': 'department'}),
        migrations.AddField(
            model_name='role', name='order',
            field=models.PositiveIntegerField(default=100, help_text='Position in the intended_for list.')),
        migrations.AlterField(
            model_name='role', name='is_active',
            field=models.BooleanField(default=True, help_text='Untick to stop offering this department without removing it from forms that already use it.')),
        migrations.CreateModel(
            name='FormAudience',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('condition', models.CharField(blank=True, help_text='e.g. "process-linked" or "exec only".', max_length=100)),
                ('form', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='audience', to='forms.form')),
                ('role', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='audience', to='forms.role', verbose_name='department')),
            ],
            options={'verbose_name': 'intended for', 'verbose_name_plural': 'intended for', 'ordering': ['role__order', 'role__name']},
        ),
        migrations.AddConstraint(
            model_name='formaudience',
            constraint=models.UniqueConstraint(fields=('form', 'role'), name='unique_form_department')),
        migrations.AddField(
            model_name='form', name='intended_for',
            field=models.ManyToManyField(blank=True, related_name='forms', through='forms.FormAudience', to='forms.role')),
    ]
