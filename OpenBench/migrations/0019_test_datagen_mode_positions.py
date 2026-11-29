from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('OpenBench', '0018_test_history'),
    ]

    operations = [
        migrations.AddField(
            model_name='test',
            name='datagen_mode',
            field=models.CharField(default='FASTCHESS', max_length=16),
        ),
        migrations.AddField(
            model_name='test',
            name='positions',
            field=models.BigIntegerField(default=0),
        ),
    ]
