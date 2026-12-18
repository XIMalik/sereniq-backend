from django.db import migrations

# Replaces every job-title role with the ten departments of the allocation guide's cross-reference table.
DEPARTMENTS = [
    ('HR', 'hr'),
    ('Operations', 'operations'),
    ('Finance and Accounting', 'finance-and-accounting'),
    ('Marketing and Communications', 'marketing-and-communications'),
    ('Sales and Business Development', 'sales-and-business-development'),
    ('IT and Technology', 'it-and-technology'),
    ('Legal and Compliance', 'legal-and-compliance'),
    ('Customer Service', 'customer-service'),
    ('Administration', 'administration'),
    ('Procurement and Supply', 'procurement-and-supply'),
]

MATRIX = {
    'EPA': [('hr', ''), ('operations', ''), ('finance-and-accounting', ''), ('marketing-and-communications', ''), ('sales-and-business-development', ''), ('it-and-technology', ''), ('legal-and-compliance', ''), ('customer-service', ''), ('administration', ''), ('procurement-and-supply', '')],
    'WDAI': [('hr', 'process-linked'), ('operations', ''), ('finance-and-accounting', ''), ('marketing-and-communications', ''), ('sales-and-business-development', ''), ('it-and-technology', ''), ('legal-and-compliance', 'only if process-linked'), ('customer-service', ''), ('administration', 'only if process-linked'), ('procurement-and-supply', '')],
    'OCEI': [('hr', 'demand-linked'), ('operations', ''), ('finance-and-accounting', ''), ('marketing-and-communications', ''), ('sales-and-business-development', ''), ('it-and-technology', ''), ('legal-and-compliance', 'only if demand-linked'), ('customer-service', ''), ('administration', 'only if demand-linked'), ('procurement-and-supply', '')],
    'CRI': [('hr', ''), ('operations', ''), ('finance-and-accounting', ''), ('marketing-and-communications', ''), ('sales-and-business-development', ''), ('it-and-technology', ''), ('legal-and-compliance', ''), ('customer-service', ''), ('administration', ''), ('procurement-and-supply', 'via "other functions"')],
    'CPDA': [('hr', 'owners'), ('operations', ''), ('finance-and-accounting', ''), ('marketing-and-communications', ''), ('sales-and-business-development', ''), ('it-and-technology', ''), ('legal-and-compliance', 'if process included'), ('customer-service', ''), ('administration', 'only if process owner'), ('procurement-and-supply', '')],
    'EILL': [('hr', 'exec only'), ('operations', 'exec only'), ('finance-and-accounting', 'exec only'), ('marketing-and-communications', 'exec only'), ('sales-and-business-development', 'exec only'), ('it-and-technology', 'exec only'), ('legal-and-compliance', 'exec only')],
    'ESS': [('hr', 'selected'), ('operations', 'selected'), ('finance-and-accounting', 'selected'), ('marketing-and-communications', 'selected'), ('sales-and-business-development', 'selected'), ('it-and-technology', 'selected'), ('legal-and-compliance', 'only if relevant'), ('customer-service', 'selected'), ('administration', 'only if relevant'), ('procurement-and-supply', 'only if relevant')],
    'EILL-LAB-A': [('hr', 'exec only'), ('operations', 'exec only'), ('finance-and-accounting', 'exec only'), ('marketing-and-communications', 'exec only'), ('sales-and-business-development', 'exec only'), ('it-and-technology', 'exec only'), ('legal-and-compliance', 'exec only')],
    'EILL-LAB-B': [('hr', 'exec only'), ('operations', 'exec only'), ('finance-and-accounting', 'exec only'), ('marketing-and-communications', 'exec only'), ('sales-and-business-development', 'exec only'), ('it-and-technology', 'exec only'), ('legal-and-compliance', 'exec only')],
}


def load(apps, schema_editor):
    Role = apps.get_model('forms', 'Role')
    Form = apps.get_model('forms', 'Form')
    FormAudience = apps.get_model('forms', 'FormAudience')
    Role.objects.all().delete()
    roles = {slug: Role.objects.create(name=name, slug=slug, order=n)
             for n, (name, slug) in enumerate(DEPARTMENTS, 1)}
    for form in Form.objects.filter(instrument_code__in=MATRIX):
        FormAudience.objects.bulk_create([
            FormAudience(form=form, role=roles[slug], condition=condition)
            for slug, condition in MATRIX[form.instrument_code]
        ])


class Migration(migrations.Migration):
    dependencies = [('forms', '0020_departments')]
    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
