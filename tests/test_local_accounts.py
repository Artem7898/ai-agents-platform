"""Local onboarding does not claim delivery; tokens remain single-use secrets."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections, transaction
from django.test import Client
from django.urls import reverse
from rest_framework.authtoken.models import Token as ApiToken

from src.accounts import services
from src.accounts.models import AccountToken, Identity, LocalNotification
from src.accounts.outbox import inspect_notification
from src.saas.models import Membership, Workspace
from src.saas.services import set_membership

pytestmark = pytest.mark.django_db(transaction=True)
BASE = "/console/api/accounts/"
PASSWORD = "Xenia!4708-Local"
NEW_PASSWORD = "Violet!5913-Local"


@pytest.fixture(autouse=True)
def local_accounts(settings):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.LOCAL_ACCOUNT_OUTBOX_KEYS = [Fernet.generate_key().decode()]
    settings.LOCAL_SAAS_MAX_MEMBERS = 3
    cache.clear()
    yield
    cache.clear()


def post(client, path, values, **kwargs):
    return client.post(BASE + path, json.dumps(values), content_type="application/json", **kwargs)


def notification_token(purpose, *, email=None):
    query = LocalNotification.objects.filter(token__purpose=purpose)
    if email:
        query = query.filter(token__normalized_email=email)
    return inspect_notification(query.latest("created_at"))["token"]


def create_verified(name="owner"):
    services.register(
        username=name,
        email=f"{name}@example.test",
        password=PASSWORD,
        workspace_name=f"{name} workspace",
    )
    services.verify(notification_token("verify", email=f"{name}@example.test"))
    return get_user_model().objects.get(username=name)


def test_signup_creates_inactive_managed_workspace_without_public_or_database_token():
    client = Client()
    response = post(
        client,
        "register/",
        {
            "username": "newuser",
            "email": "NewUser@Example.test",
            "password": PASSWORD,
            "workspace_name": "Equipo español",
        },
    )
    assert response.status_code == 202
    assert response.json() == {
        "accepted": True,
        "delivery": "local_outbox",
        "verification_source": "local",
    }
    user = get_user_model().objects.get(username="newuser")
    assert not user.is_active and not user.is_staff and not user.is_superuser
    workspace = Workspace.objects.get(owner=user)
    assert workspace.enrollment_mode == "managed"
    assert Membership.objects.get(workspace=workspace, user=user).role == "owner"
    identity = Identity.objects.get(user=user)
    assert identity.normalized_email == "newuser@example.test"
    assert identity.verified_at is None and identity.pending_signup_activation
    assert not services.identity_is_verified(user)
    token = notification_token("verify")
    stored = json.dumps(list(AccountToken.objects.values()), default=str)
    stored += json.dumps(list(LocalNotification.objects.values()), default=str)
    assert token not in stored and token not in response.content.decode()
    assert PASSWORD not in stored
    assert "no-store" in response["Cache-Control"]
    assert not client.login(username="newuser", password=PASSWORD)
    verified = post(client, "verify/", {"token": token})
    assert verified.status_code == 200
    assert verified.json() == {"verified": True, "verification_source": "local"}
    identity.refresh_from_db()
    assert not identity.pending_signup_activation
    assert services.identity_is_verified(user.pk)
    assert client.login(username="newuser", password=PASSWORD)
    assert post(client, "verify/", {"token": token}).status_code == 400


def test_duplicate_signup_and_reset_request_do_not_enumerate_accounts():
    create_verified()
    client = Client()
    duplicate = post(
        client,
        "register/",
        {
            "username": "owner",
            "email": "owner@example.test",
            "password": PASSWORD,
            "workspace_name": "ignored",
        },
    )
    fresh = post(
        client,
        "register/",
        {
            "username": "another",
            "email": "another@example.test",
            "password": PASSWORD,
            "workspace_name": "Another",
        },
    )
    assert duplicate.status_code == fresh.status_code == 202
    assert duplicate.json() == fresh.json()
    assert get_user_model().objects.count() == 2
    known = post(client, "reset/request/", {"email": "owner@example.test"})
    unknown = post(client, "reset/request/", {"email": "unknown@example.test"})
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()


@pytest.mark.parametrize("debug,enabled", [(False, True), (True, False)])
def test_local_account_routes_fail_closed_outside_explicit_local_mode(settings, debug, enabled):
    settings.DEBUG = debug
    settings.LOCAL_SAAS_ENABLED = enabled
    response = post(
        Client(),
        "register/",
        {
            "username": "newuser",
            "email": "newuser@example.test",
            "password": PASSWORD,
            "workspace_name": "Demo",
        },
    )
    assert response.status_code == 403
    assert not get_user_model().objects.exists()
    with pytest.raises(CommandError):
        call_command("local_account_outbox", "--list", stdout=io.StringIO())


def test_missing_outbox_key_and_invalid_password_leave_no_partial_registration(settings):
    values = {
        "username": "newuser",
        "email": "newuser@example.test",
        "password": PASSWORD,
        "workspace_name": "Demo",
    }
    settings.LOCAL_ACCOUNT_OUTBOX_KEYS = []
    assert post(Client(), "register/", values).status_code == 503
    assert not get_user_model().objects.exists()
    assert not Workspace.objects.exists()
    settings.LOCAL_ACCOUNT_OUTBOX_KEYS = [Fernet.generate_key().decode()]
    values["password"] = "12345678"
    assert post(Client(), "register/", values).status_code == 400
    assert not get_user_model().objects.exists()


def test_account_commands_require_csrf_and_reject_ambiguous_or_oversized_json():
    client = Client(enforce_csrf_checks=True)
    values = {
        "username": "newuser",
        "email": "newuser@example.test",
        "password": PASSWORD,
        "workspace_name": "Demo",
    }
    assert post(client, "register/", values).status_code == 403
    token = client.get("/console/api/session/").json()["csrf_token"]
    assert post(client, "register/", values, HTTP_X_CSRFTOKEN=token).status_code == 202
    response = client.post(
        BASE + "verify/",
        '{"token":"first","token":"second"}',
        content_type="application/json",
        HTTP_X_CSRFTOKEN=token,
    )
    assert response.status_code == 400
    assert client.post(
        BASE + "verify/",
        json.dumps({"token": "a" * 25000}),
        content_type="application/json",
        HTTP_X_CSRFTOKEN=token,
    ).status_code in {400, 413}


def test_local_account_throttling_uses_generic_errors_and_fails_closed(monkeypatch):
    client = Client()
    for _ in range(10):
        assert post(client, "reset/request/", {"email": "nobody@example.test"}).status_code == 202
    assert post(client, "reset/request/", {"email": "nobody@example.test"}).status_code == 429

    def unavailable(*args, **kwargs):
        raise RuntimeError("cache down")

    monkeypatch.setattr(cache, "add", unavailable)
    assert post(client, "reset/request/", {"email": "else@example.test"}).status_code == 503


def test_expired_or_wrong_purpose_token_never_activates_account():
    services.register(
        username="newuser",
        email="newuser@example.test",
        password=PASSWORD,
        workspace_name="Demo",
    )
    token = notification_token("verify")
    row = AccountToken.objects.get(purpose="verify")
    # Keep lifetime valid in the ledger while moving the test clock forwards.
    from unittest.mock import patch

    with patch("src.accounts.services.timezone.now", return_value=row.expires_at):
        with pytest.raises(ValidationError):
            services.verify(token)
    assert not get_user_model().objects.get(username="newuser").is_active
    with pytest.raises(ValidationError):
        services.confirm_reset(token, NEW_PASSWORD)
    assert AccountToken.objects.get(pk=row.pk).consumed_at is None


def test_password_reset_invalidates_browser_sessions_api_credentials_and_replay():
    user = create_verified()
    browser = Client()
    assert browser.login(username=user.username, password=PASSWORD)
    credential = ApiToken.objects.create(user=user)
    services.request_reset("owner@example.test")
    token = notification_token("reset")
    assert (
        post(Client(), "reset/confirm/", {"token": token, "password": NEW_PASSWORD}).status_code
        == 200
    )
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert not ApiToken.objects.filter(pk=credential.pk).exists()
    assert not browser.get("/console/api/session/").json()["authenticated"]
    assert (
        post(Client(), "reset/confirm/", {"token": token, "password": PASSWORD}).status_code == 400
    )


def test_password_change_or_new_reset_invalidates_old_reset_token():
    user = create_verified()
    services.request_reset("owner@example.test")
    old = notification_token("reset")
    services.request_reset("owner@example.test")
    with pytest.raises(ValidationError):
        services.confirm_reset(old, NEW_PASSWORD)
    latest = notification_token("reset")
    user.set_password("Different!9137-Safe")
    user.save(update_fields=["password"])
    with pytest.raises(ValidationError):
        services.confirm_reset(latest, NEW_PASSWORD)


def test_legacy_identity_enrollment_requires_current_session_and_does_not_claim_others_email():
    User = get_user_model()
    owner = User.objects.create_user(
        username="legacy", email="same@example.test", password=PASSWORD
    )
    User.objects.create_user(username="legacy2", email="same@example.test")
    client = Client()
    assert post(client, "verification/request/", {"email": "local@example.test"}).status_code == 401
    client.force_login(owner)
    assert post(client, "verification/request/", {"email": "same@example.test"}).status_code == 202
    assert not Identity.objects.exists()
    assert post(client, "verification/request/", {"email": "local@example.test"}).status_code == 202
    assert Identity.objects.get(user=owner).verified_at is None
    services.verify(notification_token("verify"))
    assert services.identity_is_verified(owner)
    assert not Workspace.objects.exists()  # Legacy enrollment remains an explicit separate step.


def test_verification_requires_current_active_legacy_account():
    User = get_user_model()
    owner = User.objects.create_user(username="legacy", email="legacy@example.test")
    services.request_verification(owner, owner.email)
    User.objects.filter(pk=owner.pk).update(is_active=False)

    with pytest.raises(PermissionDenied):
        services.request_verification(owner, owner.email)
    with pytest.raises(ValidationError):
        services.verify(notification_token("verify"))

    owner.refresh_from_db()
    assert not owner.is_active
    assert Identity.objects.get(user=owner).verified_at is None
    assert AccountToken.objects.filter(identity__user=owner).count() == 1


def test_admin_disabling_user_retires_local_token_after_reenable():
    User = get_user_model()
    legacy = User.objects.create_user(username="legacy", email="legacy@example.test")
    admin = User.objects.create_superuser(username="admin", password=PASSWORD)
    services.request_verification(legacy, legacy.email)
    client = Client()
    client.force_login(admin)
    url = reverse("admin:auth_user_change", args=[legacy.pk])
    form = {
        "username": legacy.username,
        "email": legacy.email,
        "date_joined_0": legacy.date_joined.date().isoformat(),
        "date_joined_1": legacy.date_joined.time().isoformat(),
    }

    assert client.post(url, form).status_code == 302
    legacy.refresh_from_db()
    assert not legacy.is_active
    assert AccountToken.objects.get(identity__user=legacy).consumed_at is not None

    assert client.post(url, form | {"is_active": "on"}).status_code == 302
    legacy.refresh_from_db()
    assert legacy.is_active
    with pytest.raises(ValidationError):
        services.verify(notification_token("verify"))
    services.request_verification(legacy, legacy.email)
    services.verify(notification_token("verify"))
    assert services.identity_is_verified(legacy)


@pytest.mark.postgresql
def test_admin_cancel_pending_signup_serializes_with_verification(monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock check")
    User = get_user_model()
    admin = User.objects.create_superuser(username="admin", password=PASSWORD)
    services.register(
        username="pending",
        email="pending@example.test",
        password=PASSWORD,
        workspace_name="Demo",
    )
    user = User.objects.get(username="pending")
    token = notification_token("verify")
    metadata_checked = Event()
    check = services._check

    def observe_check(*args):
        check(*args)
        metadata_checked.set()

    def verify_in_another_transaction():
        try:
            with pytest.raises(ValidationError):
                services.verify(token)
        finally:
            connections.close_all()

    monkeypatch.setattr(services, "_check", observe_check)
    client = Client()
    client.force_login(admin)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            User.objects.select_for_update().get(pk=user.pk)
            verification = pool.submit(verify_in_another_transaction)
            assert metadata_checked.wait(timeout=10)
            response = client.post(
                reverse("admin:auth_user_changelist"),
                {"action": "disable_and_revoke_local_tokens", "_selected_action": user.pk},
            )
            assert response.status_code == 302
        verification.result(timeout=10)

    user.refresh_from_db()
    assert not user.is_active
    identity = Identity.objects.get(user=user)
    assert identity.verified_at is None and not identity.pending_signup_activation
    assert AccountToken.objects.get(identity=identity).consumed_at is not None


def test_invitation_is_bound_to_verified_identity_role_and_single_use():
    owner = create_verified()
    member = create_verified("member")
    stranger = create_verified("stranger")
    workspace = Workspace.objects.get(owner=owner)
    services.invite(actor=owner, workspace=workspace, email="member@example.test", role="operator")
    token = notification_token("invite")
    with pytest.raises(PermissionDenied):
        services.accept_invitation(actor=stranger, raw=token)
    assert AccountToken.objects.get(purpose="invite").consumed_at is None
    assert services.accept_invitation(actor=member, raw=token).pk == workspace.pk
    membership = Membership.objects.get(workspace=workspace, user=member)
    assert membership.role == "operator" and membership.active
    assert not member.is_staff
    with pytest.raises(ValidationError):
        services.accept_invitation(actor=member, raw=token)


def test_invitation_rechecks_inviter_revocation_and_pending_member_cap():
    owner, admin, member = (
        create_verified(),
        create_verified("adminuser"),
        create_verified("member"),
    )
    workspace = Workspace.objects.get(owner=owner)
    set_membership(owner, workspace, admin, role="admin")
    services.invite(actor=admin, workspace=workspace, email="member@example.test", role="operator")
    token = notification_token("invite")
    set_membership(owner, workspace, admin, active=False)
    with pytest.raises(PermissionDenied):
        services.accept_invitation(actor=member, raw=token)
    services.invite(actor=owner, workspace=workspace, email="another@example.test", role="billing")
    with pytest.raises(ValidationError):
        services.invite(
            actor=owner, workspace=workspace, email="overflow@example.test", role="operator"
        )
    assert not Membership.objects.filter(workspace=workspace, user=member).exists()


def test_invitation_api_never_returns_token_and_cross_workspace_actor_is_denied():
    owner, outsider = create_verified(), create_verified("outsider")
    workspace = Workspace.objects.get(owner=owner)
    client = Client()
    client.force_login(owner)
    response = post(
        client,
        "invitations/",
        {"email": "guest@example.test", "role": "billing"},
        HTTP_X_WORKSPACE_ID=str(workspace.pk),
    )
    assert response.status_code == 202
    token = notification_token("invite")
    response = client.get(BASE + "invitations/", HTTP_X_WORKSPACE_ID=str(workspace.pk))
    assert response.status_code == 200
    assert token not in response.content.decode()
    assert set(response.json()["results"][0]) == {
        "id",
        "email",
        "role",
        "created_at",
        "expires_at",
        "consumed",
    }
    client.force_login(outsider)
    assert (
        client.get(BASE + "invitations/", HTTP_X_WORKSPACE_ID=str(workspace.pk)).status_code == 403
    )
    with pytest.raises(ValidationError):
        services.invite(actor=owner, workspace=workspace, email="owner2@example.test", role="owner")


def test_full_workspace_invite_returns_policy_conflict_without_creating_notification():
    owner = create_verified()
    first, second = create_verified("first"), create_verified("second")
    workspace = Workspace.objects.get(owner=owner)
    set_membership(owner, workspace, first, role="operator")
    set_membership(owner, workspace, second, role="billing")
    assert Membership.objects.filter(workspace=workspace, active=True).count() == 3
    initial_tokens, initial_messages = (
        AccountToken.objects.count(),
        LocalNotification.objects.count(),
    )
    client = Client()
    client.force_login(owner)
    response = post(
        client,
        "invitations/",
        {"email": "guest@example.test", "role": "operator"},
        HTTP_X_WORKSPACE_ID=str(workspace.pk),
    )
    assert response.status_code == 409
    assert response.json() == {"code": "trial_member_limit"}
    assert "no-store" in response["Cache-Control"]
    assert AccountToken.objects.count() == initial_tokens
    assert LocalNotification.objects.count() == initial_messages
    assert Membership.objects.filter(workspace=workspace, active=True).count() == 3


def test_full_workspace_accept_preserves_invitation_until_capacity_is_available():
    owner = create_verified()
    first, second, guest = (
        create_verified("first"),
        create_verified("second"),
        create_verified("guest"),
    )
    workspace = Workspace.objects.get(owner=owner)
    set_membership(owner, workspace, first, role="operator")
    services.invite(actor=owner, workspace=workspace, email="guest@example.test", role="billing")
    token = notification_token("invite")
    set_membership(owner, workspace, second, role="operator")
    initial_messages = LocalNotification.objects.count()
    client = Client()
    client.force_login(guest)
    response = post(client, "invitations/accept/", {"token": token})
    assert response.status_code == 409
    assert response.json() == {"code": "trial_member_limit"}
    assert token not in response.content.decode()
    assert "no-store" in response["Cache-Control"]
    assert AccountToken.objects.get(purpose="invite").consumed_at is None
    assert not Membership.objects.filter(workspace=workspace, user=guest).exists()
    assert LocalNotification.objects.count() == initial_messages
    set_membership(owner, workspace, second, active=False)
    resumed = post(client, "invitations/accept/", {"token": token})
    assert resumed.status_code == 200
    assert resumed.json() == {"accepted": True, "workspace_id": str(workspace.pk)}
    assert AccountToken.objects.get(purpose="invite").consumed_at is not None
    assert Membership.objects.get(workspace=workspace, user=guest).role == "billing"
    assert Membership.objects.filter(workspace=workspace, active=True).count() == 3
    assert LocalNotification.objects.count() == initial_messages


def test_trusted_outbox_cli_is_metadata_only_unless_explicit_message_requested(settings):
    create_verified()
    row = LocalNotification.objects.get()
    token = notification_token("verify")
    output = io.StringIO()
    call_command("local_account_outbox", "--list", stdout=output)
    assert token not in output.getvalue() and "encrypted_payload" not in output.getvalue()
    output = io.StringIO()
    call_command("local_account_outbox", "--message", str(row.pk), stdout=output)
    assert json.loads(output.getvalue())["token"] == token
    settings.LOCAL_ACCOUNT_OUTBOX_KEYS = [Fernet.generate_key().decode()]
    with pytest.raises(CommandError):
        call_command("local_account_outbox", "--message", str(row.pk), stdout=io.StringIO())


@pytest.mark.postgresql
def test_concurrent_verification_consumes_exactly_one_token():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock check")
    services.register(
        username="newuser",
        email="newuser@example.test",
        password=PASSWORD,
        workspace_name="Demo",
    )
    token = notification_token("verify")

    def attempt():
        try:
            services.verify(token)
            return "verified"
        except ValidationError:
            return "used"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(outcomes) == ["used", "verified"]
    assert Identity.objects.get().verified_at is not None
