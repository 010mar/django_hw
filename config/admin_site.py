import time
from urllib.parse import urlencode

from allauth.mfa.utils import is_mfa_enabled
from django.conf import settings
from django.contrib.admin import AdminSite
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

AUTH_METHODS_SESSION_KEY = 'account_authentication_methods'
AUTH_METHODS_USER_SESSION_KEY = 'account_authentication_methods_user'
MFA_METHOD = 'mfa'


def _has_recent_mfa(request) -> bool:
    user = request.user
    if not user.is_authenticated:
        return False
    if request.session.get(AUTH_METHODS_USER_SESSION_KEY) != (
        user._meta.pk.value_to_string(user)
    ):
        return False
    max_age = getattr(settings, 'ADMIN_MFA_MAX_AGE_SECONDS', 12 * 60 * 60)
    now = time.time()
    for record in request.session.get(AUTH_METHODS_SESSION_KEY, []):
        if not isinstance(record, dict) or record.get('method') != MFA_METHOD:
            continue
        try:
            authenticated_at = float(record.get('at', 0))
        except (TypeError, ValueError):
            continue
        if 0 <= now - authenticated_at <= max_age:
            return True
    return False


class SecureAdminSite(AdminSite):
    site_header = 'Администрирование'
    site_title = 'Администрирование'
    index_title = 'Администрирование'

    def has_permission(self, request):
        user = request.user
        return bool(
            user.is_active
            and user.is_staff
            and is_mfa_enabled(user)
            and _has_recent_mfa(request)
        )

    def login(self, request, extra_context=None):
        if request.user.is_authenticated and self.has_permission(request):
            return HttpResponseRedirect(
                reverse('admin:index', current_app=self.name),
            )
        if request.user.is_authenticated:
            return render(request, 'admin/mfa_required.html', status=403)
        next_url = request.GET.get('next') or reverse(
            'admin:index', current_app=self.name,
        )
        if not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = reverse('admin:index', current_app=self.name)
        return HttpResponseRedirect(
            f"{reverse('account_login')}?{urlencode({'next': next_url})}",
        )
