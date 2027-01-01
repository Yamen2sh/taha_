from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [('halaqat', '0025_teacher_account_can_add_sabr')]

    operations = [
        migrations.AddField(
            model_name='recitation', name='naqarat',
            field=models.PositiveSmallIntegerField(default=0, verbose_name='عدد النقرات'),
        ),
        migrations.AddField(
            model_name='recitation', name='raddat',
            field=models.PositiveSmallIntegerField(default=0, verbose_name='عدد الردّات'),
        ),
    ]
