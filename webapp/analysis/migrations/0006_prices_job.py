from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("analysis", "0005_job_cancel")]

    operations = [
        migrations.AlterField(
            model_name="batchrun",
            name="kind",
            field=models.CharField(choices=[("load_lists", "Load lists"), ("load_actions", "Corporate actions"), ("fetch", "Download filings"), ("import", "Import filings"), ("calculate", "Calculate ratios"), ("value", "Value companies"), ("prices", "Fetch prices"), ("update", "Update"), ("backup", "Backup"), ("restore", "Restore")], max_length=12),
        ),
    ]
