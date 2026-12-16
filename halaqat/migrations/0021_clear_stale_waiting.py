from django.db import migrations


def clear_stale(apps, schema_editor):
    """طلاب أُسندوا لحلقة وبقي عليهم وسم الانتظار فاختفوا من الحضور."""
    Student = apps.get_model('halaqat', 'Student')
    Student.objects.using(schema_editor.connection.alias).filter(
        circle__isnull=False, withdrawn_at__isnull=True, waiting_since__isnull=False,
    ).update(waiting_since=None)


class Migration(migrations.Migration):
    dependencies = [('halaqat', '0020_mark_teacher_accounts')]
    operations = [migrations.RunPython(clear_stale, migrations.RunPython.noop)]
