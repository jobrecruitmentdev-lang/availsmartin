import time
from importlib import import_module
from django.conf import settings
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.urls import set_urlconf
from django.utils.cache import patch_vary_headers
from django.utils.deprecation import MiddlewareMixin
from django.utils.http import http_date

from availsmart.urlconf_loader import get_urlconf_for_slug
from dashboard.portal_config import get_active_admin_slug


def is_admin_portal_path(path, admin_slug):
    """
    Match exact segment boundaries so `/access/` matches while `/accessories/` does not.
    """
    prefix = f'/{admin_slug}'
    return path == prefix or path.startswith(f'{prefix}/')


class DynamicAdminPortalMiddleware:
    """
    Attach the live database-configured admin URLConf to each incoming request.

    This guarantees all WSGI/Gunicorn workers immediately serve the newly saved
    admin path and return 404 on obsolete admin paths without a server restart.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        active_slug = get_active_admin_slug()
        urlconf = get_urlconf_for_slug(active_slug)

        request.admin_portal_slug = active_slug
        request.urlconf = urlconf
        set_urlconf(urlconf)
        try:
            response = self.get_response(request)
        finally:
            set_urlconf(None)

        effective_slug = getattr(request, 'admin_portal_slug', active_slug)
        if is_admin_portal_path(request.path_info, effective_slug):
            response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
            response.setdefault('Cache-Control', 'no-store, private')

        return response


class DualSessionMiddleware(MiddlewareMixin):
    """
    Isolated Multi-Session Engine for AvailSmart.

    100% isolates Secret Admin Dashboard (/<active_slug>/*) from Customer Storefront (/*):
    - Admin routes (/<active_slug>/*): Dedicated admin cookie scoped to Path='/<active_slug>/'.
      The browser's native security layer refuses to send this cookie to any storefront URL.
    - Customer Storefront (/*): Dedicated cookie 'avail_smart_session' with Path='/'.

    Zero session collision, zero automatic crossover across tabs, zero leakage of secret paths.
    """

    def __init__(self, get_response):
        super().__init__(get_response)
        engine = import_module(settings.SESSION_ENGINE)
        self.SessionStore = engine.SessionStore

    def _get_cookie_config(self, request):
        path = request.path_info
        admin_cookie = getattr(settings, 'ADMIN_SESSION_COOKIE_NAME', 'benzo_admin_session')
        active_slug = getattr(request, 'admin_portal_slug', None) or get_active_admin_slug()

        if is_admin_portal_path(path, active_slug):
            return admin_cookie, f'/{active_slug}/'
        elif (
            path == '/django-admin'
            or path.startswith('/django-admin/')
            or path == '/admin'
            or path.startswith('/admin/')
        ):
            return admin_cookie, '/'

        customer_cookie = getattr(settings, 'CUSTOMER_SESSION_COOKIE_NAME', 'avail_smart_session')
        return customer_cookie, '/'

    def process_request(self, request):
        cookie_name, cookie_path = self._get_cookie_config(request)
        admin_cookie = getattr(settings, 'ADMIN_SESSION_COOKIE_NAME', 'benzo_admin_session')
        session_key = request.COOKIES.get(cookie_name)
        request.session = self.SessionStore(session_key)
        request._session_cookie_name = cookie_name
        request._session_cookie_path = cookie_path

        # STRICT SEPARATION: If storefront session contains a staff/admin user, purge it immediately.
        # Administrative accounts can ONLY be authenticated inside the private portal.
        if cookie_name != admin_cookie and '_auth_user_id' in request.session:
            user_id = request.session.get('_auth_user_id')
            try:
                from accounts.models import User
                u = User.objects.filter(pk=user_id).values('is_staff', 'is_superuser').first()
                if u and (u['is_staff'] or u['is_superuser']):
                    request.session.flush()
            except Exception:
                pass

    def process_response(self, request, response):
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response

        cookie_name = getattr(request, '_session_cookie_name', None)
        cookie_path = getattr(request, '_session_cookie_path', '/')
        if not cookie_name:
            cookie_name, cookie_path = self._get_cookie_config(request)

        # Silently purge legacy cookies from previous versions if present
        if 'sessionid' in request.COOKIES:
            response.delete_cookie('sessionid', path='/')
        if 'admin_sessionid' in request.COOKIES:
            response.delete_cookie('admin_sessionid', path='/')

        # When the admin portal slug changes mid-request, expire the cookie on the old path
        obsolete_cookie_path = getattr(request, '_obsolete_admin_cookie_path', None)
        if obsolete_cookie_path and obsolete_cookie_path != cookie_path:
            response.delete_cookie(
                cookie_name,
                path=obsolete_cookie_path,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )

        if cookie_name in request.COOKIES and empty:
            response.delete_cookie(
                cookie_name,
                path=cookie_path,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            need_vary_cookie = True
        else:
            need_vary_cookie = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires_time = time.time() + max_age
                    expires = http_date(expires_time)

                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError:
                        raise SessionInterrupted(
                            "The request's session was deleted before the "
                            "request completed."
                        )
                    response.set_cookie(
                        cookie_name,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=cookie_path,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
                    need_vary_cookie = True

        if need_vary_cookie:
            patch_vary_headers(response, ("Cookie",))
        return response
