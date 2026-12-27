from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("tracker", "0005_library_tracker"),
    ]

    operations = [
        migrations.RemoveField(model_name="recording", name="is_public"),
        migrations.RemoveField(model_name="recording", name="play_processed"),
        migrations.RemoveField(model_name="recording", name="processed_audio"),
        migrations.RemoveField(model_name="recording", name="processing_preset"),
    ]
