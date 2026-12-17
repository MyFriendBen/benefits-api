from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("screener", "0183_assistantmessage_intents"),
    ]

    operations = [
        migrations.AddField(
            model_name="benjismsdelivery",
            name="stopped_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
