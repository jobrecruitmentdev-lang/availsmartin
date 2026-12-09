from django.db import migrations


def seed_default_portal_config(apps, schema_editor):
    AdminPortalConfig = apps.get_model('dashboard', 'AdminPortalConfig')
    AdminPortalConfig.objects.get_or_create(
        pk=1,
        defaults={'admin_slug': 'benzo'},
    )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_default_portal_config, reverse_code=noop_reverse),
    ]
