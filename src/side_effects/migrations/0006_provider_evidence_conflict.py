from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("side_effects", "0005_approval_revocation"),
    ]

    operations = [
        migrations.AlterField(
            model_name="operationtransition",
            name="reason_code",
            field=models.CharField(
                choices=[
                    ("intent_recorded", "Intent recorded"),
                    ("baseline_imported", "Existing state imported; earlier history unavailable"),
                    ("lease_expired", "Worker lease expired"),
                    ("provider_binding_changed", "Provider binding changed"),
                    ("retry_denied", "Retry safety check denied dispatch"),
                    ("owner_authorization_changed", "Intent owner authorization changed"),
                    ("dispatch_budget_exhausted", "Dispatch budget exhausted"),
                    ("revocation_requested", "Approval revocation recorded"),
                    ("dispatch_authorized", "Local dispatch authorized"),
                    ("dispatch_claimed", "Dispatch claimed"),
                    ("dispatch_guard_denied", "Final dispatch guard denied request"),
                    ("dispatch_observed", "Dispatch result observed"),
                    ("provider_evidence_observed", "Provider evidence observed"),
                    ("provider_evidence_conflict", "Conflicting provider evidence"),
                    ("reconciliation_budget_exhausted", "Reconciliation budget exhausted"),
                    ("reconciliation_claimed", "Reconciliation claimed"),
                    ("reconciliation_observed", "Reconciliation result observed"),
                    ("retry_prepared", "Retry prepared after reconciliation"),
                    ("review_queued", "Operator review queued"),
                    ("review_hold", "Operator requested hold"),
                    ("access_policy_held", "Workspace access policy held dispatch"),
                ],
                max_length=40,
            ),
        ),
    ]
