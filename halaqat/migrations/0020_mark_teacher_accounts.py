from django.db import migrations


def mark_teacher_accounts(apps, schema_editor):
    """يحافظ على هوية حساب الأستاذ إن أزيل الربط أو حُذف الأستاذ لاحقاً."""
    Group = apps.get_model('auth', 'Group')
    User = apps.get_model('auth', 'User')
    Account = apps.get_model('halaqat', 'TeacherAccount')
    db = schema_editor.connection.alias
    group, _ = Group.objects.using(db).get_or_create(name='أستاذ')
    user_ids = Account.objects.using(db).filter(user__is_superuser=False).values_list('user_id', flat=True)
    through = User.groups.through
    through.objects.using(db).bulk_create(
        [through(user_id=user_id, group_id=group.pk) for user_id in user_ids],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [('halaqat', '0019_student_phone_order_studentextraphone')]
    operations = [migrations.RunPython(mark_teacher_accounts, migrations.RunPython.noop)]
