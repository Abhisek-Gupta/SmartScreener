"""Valuations of two kinds: one default value per company for screens, and full runs saved on request.

The runs stored so far were all made by the batch, so they become default values. The current ones keep their place;
earlier ones stay as they are until they are removed.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("analysis", "0002_valuation"),
    ]

    operations = [
        migrations.AddField(
            model_name="valuationrun",
            name="kind",
            field=models.CharField(choices=[("default", "Default, for screens"), ("saved", "Saved on request")], default="default", max_length=8),
        ),
        migrations.AlterField(
            model_name="valuationrun",
            name="kind",
            field=models.CharField(choices=[("default", "Default, for screens"), ("saved", "Saved on request")], default="saved", max_length=8),
        ),
        migrations.AlterField(
            model_name="valuationrun",
            name="is_current",
            field=models.BooleanField(default=False, help_text="The default value that pages and screens show"),
        ),
        migrations.AlterField(
            model_name="valuationrun",
            name="record",
            field=models.JSONField(blank=True, default=dict, help_text="Saved runs: the full record of finlib/valuation/store.py. Default values: status, notes and settings"),
        ),
    ]
