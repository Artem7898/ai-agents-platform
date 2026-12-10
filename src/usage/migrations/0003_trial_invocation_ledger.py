import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("trials", "0001_initial"),
        ("usage", "0002_llminvocation_billing_period"),
    ]

    operations = [
        migrations.AddField(
            model_name="llminvocation",
            name="trial_grant",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invocations",
                to="trials.trialgrant",
            ),
        ),
        migrations.AddField(
            model_name="llminvocation",
            name="trial_funding",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Legacy or paid"),
                    ("local", "Local"),
                    ("byok", "Customer key"),
                    ("platform", "Platform"),
                ],
                default="",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="llminvocation",
            name="trial_reserved_platform_cost",
            field=models.DecimalField(
                decimal_places=18,
                default=0,
                max_digits=50,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="llminvocation",
            name="trial_cost_reservation_active",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="llminvocation",
            name="trial_settled_platform_cost",
            field=models.DecimalField(
                blank=True,
                decimal_places=18,
                max_digits=50,
                null=True,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddConstraint(
            model_name="llminvocation",
            constraint=models.CheckConstraint(
                condition=models.Q(trial_grant__isnull=True)
                | models.Q(billing_period__isnull=True),
                name="invocation_one_access_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="llminvocation",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(trial_grant__isnull=True, trial_funding="")
                    | models.Q(
                        trial_grant__isnull=False, trial_funding__in=("local", "byok", "platform")
                    )
                ),
                name="invocation_trial_funding_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="llminvocation",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(trial_cost_reservation_active=False)
                    | models.Q(trial_grant__isnull=False, trial_funding="platform")
                ),
                name="invocation_trial_cost_hold_source",
            ),
        ),
    ]
