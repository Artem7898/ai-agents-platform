from django.urls import path

from . import api, deletion_api

urlpatterns = [
    path("deletion-request/", deletion_api.request_deletion, name="account-deletion-request"),
    path("register/", api.register, name="local-account-register"),
    path("verify/", api.verify, name="local-account-verify"),
    path(
        "verification/request/", api.request_verification, name="local-account-request-verification"
    ),
    path("reset/request/", api.request_reset, name="local-account-reset-request"),
    path("reset/confirm/", api.confirm_reset, name="local-account-reset-confirm"),
    path("invitations/", api.invitations, name="local-account-invitations"),
    path("invitations/accept/", api.accept_invitation, name="local-account-accept-invitation"),
]
