# M2136: bleaching status for Benthic LIT and PIT. Squashes the branch's earlier bleaching
# migrations into one: include_bleaching on the method, an integer bleaching_status on
# observations, and bleaching fields on the obs, SU and SE summary tables.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0141_auditrecord_delete_event_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="benthiclit",
            name="include_bleaching",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="obsbenthiclit",
            name="bleaching_status",
            field=models.PositiveSmallIntegerField(
                blank=True,
                choices=[
                    (0, "Normal"),
                    (1, "Pale"),
                    (2, "Partially bleached"),
                    (3, "Fully bleached"),
                    (4, "Recent bleaching mortality"),
                ],
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="benthiclitobsmodel",
            name="include_bleaching",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="benthiclitobsmodel",
            name="bleaching_status",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitobsmodel",
            name="bleaching_status_name",
            field=models.CharField(blank=True, max_length=100, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsumodel",
            name="include_bleaching",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="benthiclitsumodel",
            name="bleaching_hard_coral_length",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsumodel",
            name="bleaching_soft_coral_length",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsumodel",
            name="percent_bleached_hard_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsumodel",
            name="percent_bleached_soft_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsumodel",
            name="bleaching_status_amounts",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="bleaching_sample_unit_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="bleaching_hard_coral_sample_unit_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="bleaching_soft_coral_sample_unit_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="bleaching_hard_coral_length",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="bleaching_soft_coral_length",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="percent_bleached_hard_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthiclitsemodel",
            name="percent_bleached_soft_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpit",
            name="include_bleaching",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="obsbenthicpit",
            name="bleaching_status",
            field=models.PositiveSmallIntegerField(
                blank=True,
                choices=[
                    (0, "Normal"),
                    (1, "Pale"),
                    (2, "Partially bleached"),
                    (3, "Fully bleached"),
                    (4, "Recent bleaching mortality"),
                ],
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="benthicpitobsmodel",
            name="include_bleaching",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="benthicpitobsmodel",
            name="bleaching_status",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitobsmodel",
            name="bleaching_status_name",
            field=models.CharField(blank=True, max_length=100, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsumodel",
            name="include_bleaching",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="benthicpitsumodel",
            name="bleaching_hard_coral_points",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsumodel",
            name="bleaching_soft_coral_points",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsumodel",
            name="percent_bleached_hard_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsumodel",
            name="percent_bleached_soft_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsumodel",
            name="bleaching_status_amounts",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="bleaching_sample_unit_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="bleaching_hard_coral_sample_unit_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="bleaching_soft_coral_sample_unit_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="bleaching_hard_coral_points",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="bleaching_soft_coral_points",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="percent_bleached_hard_coral",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="benthicpitsemodel",
            name="percent_bleached_soft_coral",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
