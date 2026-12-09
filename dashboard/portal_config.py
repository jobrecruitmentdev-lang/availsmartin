import logging
import re
from urllib.parse import urlparse
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction

logger = logging.getLogger(__name__)


SLUG_PATTERN = re.compile(r'^[a-z0-9](?:[a-z0-9_-]{1,46}[a-z0-9])$')

# Top-level storefront, auth, health, and Nginx/static prefixes that must never be shadowed.
RESERVED_ADMIN_SLUGS = frozenset({
    'admin',
    'django-admin',
    'accounts',
    'cart',
    'checkout',
    'orders',
    'catalog',
    'product',
    'story',
    'support',
    'legal',
    'static',
    'media',
    'healthz',
    'robots.txt',
    'sitemap.xml',
    'favicon.ico',
    'api',
    'assets',
    'well-known',
    '.well-known',
})


def get_default_admin_slug():
    """Return the configured fallback slug, normalized to lowercase without slashes."""
    raw = getattr(settings, 'ADMIN_PORTAL_DEFAULT_SLUG', 'benzo') or 'benzo'
    cleaned = str(raw).strip().strip('/').lower()
    return cleaned or 'benzo'


def normalize_and_validate_admin_slug(raw_slug):
    """
    Validate and normalize a candidate admin portal URL segment.

    Accepts values like 'access' or '/access/' and rejects empty strings,
    nested paths, invalid characters, and reserved storefront/server routes.
    """
    if raw_slug is None:
        raise ValidationError("Please enter a URL slug.")

    raw_text = str(raw_slug).strip()
    if '?' in raw_text or '#' in raw_text:
        raise ValidationError("Do not include query parameters (?) or hash fragments (#).")

    if '://' in raw_text:
        parsed = urlparse(raw_text)
        allowed_hosts = {h.lower() for h in getattr(settings, 'ALLOWED_HOSTS', []) if h and h != '*'}
        allowed_hosts.update({'availsmart.in', 'www.availsmart.in', '127.0.0.1', 'localhost'})
        hostname = (parsed.hostname or '').lower()
        if not hostname or hostname not in allowed_hosts:
            raise ValidationError("Enter a URL slug (e.g. access) or a URL on this domain.")
        raw_text = parsed.path or ''

    cleaned = raw_text.strip('/').lower()
    if not cleaned:
        raise ValidationError("URL slug cannot be empty.")

    if '/' in cleaned:
        raise ValidationError("Use a single URL segment without nested slashes (e.g. access).")

    if not SLUG_PATTERN.match(cleaned):
        raise ValidationError(
            "Use 3 to 48 characters: lowercase letters, numbers, hyphens (-), or underscores (_), "
            "starting and ending with a letter or number."
        )

    if cleaned in RESERVED_ADMIN_SLUGS:
        raise ValidationError(
            f"'{cleaned}' is reserved by the storefront or server and cannot be used as the admin URL."
        )

    return cleaned


def get_active_admin_slug():
    """
    Fetch the currently active admin portal URL slug from the database.

    Falls back cleanly to DEFAULT_ADMIN_PORTAL_SLUG before migrations run or
    when the app registry is not yet initialized.
    """
    fallback = get_default_admin_slug()
    if not apps.ready:
        return fallback

    try:
        from dashboard.models import AdminPortalConfig

        slug = (
            AdminPortalConfig.objects.filter(pk=1)
            .values_list('admin_slug', flat=True)
            .first()
        )
        if not slug:
            return fallback

        cleaned = str(slug).strip().strip('/').lower()
        if cleaned and SLUG_PATTERN.match(cleaned) and cleaned not in RESERVED_ADMIN_SLUGS:
            return cleaned
    except (DatabaseError, RuntimeError) as exc:
        logger.warning("Admin portal slug lookup fell back to default: %s", exc)
        return fallback

    return fallback


def update_admin_portal_slug(new_slug, user=None, ip_address=None):
    """
    Atomically validate and switch the active admin portal URL slug, record an audit
    entry, and refresh the in-process ROOT_URLCONF.
    """
    validated_slug = normalize_and_validate_admin_slug(new_slug)

    from dashboard.models import AdminPortalConfig, AdminPortalSlugHistory
    from availsmart.urlconf_loader import sync_root_urlconf

    with transaction.atomic():
        config = AdminPortalConfig.objects.select_for_update().filter(pk=1).first()
        if config is None:
            config = AdminPortalConfig.objects.create(
                pk=1,
                admin_slug=get_default_admin_slug(),
            )

        old_slug = config.admin_slug
        if old_slug == validated_slug:
            raise ValidationError(f"/{validated_slug}/ is already the active admin portal URL.")

        config.previous_slug = old_slug
        config.admin_slug = validated_slug
        config.updated_by = user if (user and getattr(user, 'is_authenticated', False)) else None
        config.save(update_fields=['previous_slug', 'admin_slug', 'updated_by', 'updated_at'])

        AdminPortalSlugHistory.objects.create(
            old_slug=old_slug,
            new_slug=validated_slug,
            changed_by=user if (user and getattr(user, 'is_authenticated', False)) else None,
            changed_from_ip=ip_address,
        )

    sync_root_urlconf(validated_slug)
    return config, old_slug, validated_slug
