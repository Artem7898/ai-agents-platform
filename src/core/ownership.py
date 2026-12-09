"""Definition ownership is an authorization boundary, not an editable label."""

from django.core.exceptions import ValidationError


def enforce_owner_identity(instance) -> None:
    if instance._state.adding:
        return
    previous = type(instance).objects.filter(pk=instance.pk).values_list("owner_id", flat=True).first()
    if previous is not None and previous != instance.owner_id:
        raise ValidationError({"owner": "An owned definition cannot be reassigned"})
