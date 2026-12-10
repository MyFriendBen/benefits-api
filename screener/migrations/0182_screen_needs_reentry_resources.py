from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('screener', '0181_benji_sms_alarm_marks'),
    ]

    operations = [
        migrations.AddField(
            model_name='screen',
            name='needs_reentry_resources',
            field=models.BooleanField(blank=True, default=False, null=True),
        ),
    ]
