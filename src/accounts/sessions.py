"""Retire previously authenticated sessions when an account is suspended."""

from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.utils.deprecation import MiddlewareMixin

from .revocation import session_revision

_REVISION_KEY = "_account_access_revision"


@receiver(user_logged_in)
def remember_account_revision(sender, request, user, **kwargs):
    request.session[_REVISION_KEY] = session_revision(user.pk)


class AccountSessionRevocationMiddleware(MiddlewareMixin):
    def process_request(self, request):
        user = request.user
        if user.is_authenticated and request.session.get(_REVISION_KEY) != session_revision(
            user.pk
        ):
            logout(request)
