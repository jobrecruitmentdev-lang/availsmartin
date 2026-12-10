"""
Dynamic URLConf builder and bounded per-slug cache for the AvailSmart admin portal.
"""
from collections import OrderedDict
from importlib import import_module
import threading
import types

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import clear_url_caches, include, path

from catalog import views as catalog_views
from dashboard.portal_config import get_active_admin_slug
from orders import views as order_views

MAX_CACHED_URLCONFS = 5
_URLCONF_CACHE = OrderedDict()
_URLCONF_LOCK = threading.Lock()


def build_urlpatterns(admin_slug):
    """
    Build the full root URL pattern list with the dashboard mounted at `admin_slug/`.
    """
    patterns = [
        # Health & Crawlers
        path('healthz/', catalog_views.healthz_view, name='healthz'),
        path('robots.txt', catalog_views.robots_txt_view, name='robots_txt'),
        path('sitemap.xml', catalog_views.sitemap_xml_view, name='sitemap_xml'),

        # Secret Custom AvailSmart Admin Panel (Dynamic active slug)
        path(f'{admin_slug}/', include('dashboard.urls', namespace='dashboard')),
    ]

    if getattr(settings, 'ENABLE_DJANGO_ADMIN', False):
        patterns.append(path('django-admin/', admin.site.urls))

    patterns.extend([
        # E-commerce core apps
        path('accounts/', include('accounts.urls', namespace='accounts')),
        path('cart/', include('cart.urls', namespace='cart')),
        path('checkout/', order_views.checkout_view, name='checkout_direct'),
        path('orders/', include('orders.urls', namespace='orders')),
        path('', include('catalog.urls', namespace='catalog')),
    ])

    if settings.DEBUG:
        patterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
        patterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)

    return patterns


def get_urlconf_for_slug(admin_slug):
    """
    Return a hashable, module-like URLConf object cached for `(admin_slug, enable_django_admin)`.

    Django's `_get_cached_resolver(urlconf)` caches one `URLResolver` per distinct
    object, so each Gunicorn worker resolves the active admin path and returns
    404 on obsolete paths without needing a server restart.
    """
    django_admin_enabled = bool(getattr(settings, 'ENABLE_DJANGO_ADMIN', False))
    cache_key = (admin_slug, django_admin_enabled)
    with _URLCONF_LOCK:
        cached = _URLCONF_CACHE.get(cache_key)
        if cached is not None:
            _URLCONF_CACHE.move_to_end(cache_key)
            return cached

        module = types.ModuleType(f'availsmart._dynamic_urlconf_{admin_slug}_{int(django_admin_enabled)}')
        module.urlpatterns = build_urlpatterns(admin_slug)

        _URLCONF_CACHE[cache_key] = module
        while len(_URLCONF_CACHE) > MAX_CACHED_URLCONFS:
            _URLCONF_CACHE.popitem(last=False)

        return module


def sync_root_urlconf(admin_slug=None):
    """
    Synchronize `availsmart.urls.urlpatterns` and clear Django's URL caches in the
    current process so calls outside an HTTP request (e.g. tests or CLI scripts)
    resolve against the active slug.
    """
    slug = admin_slug or get_active_admin_slug()
    root_urls = import_module('availsmart.urls')
    with _URLCONF_LOCK:
        root_urls.urlpatterns = build_urlpatterns(slug)
        clear_url_caches()
