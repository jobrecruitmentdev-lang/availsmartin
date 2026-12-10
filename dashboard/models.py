from django.conf import settings
from django.db import models


class AdminPortalConfig(models.Model):
    """
    Singleton configuration storing the active URL slug for the staff admin portal.
    Row pk=1 is the single source of truth shared across all WSGI/Gunicorn workers.
    """

    admin_slug = models.CharField(
        max_length=48,
        default='benzo',
        help_text="Active top-level URL path segment for the staff admin portal (e.g. 'benzo' or 'access').",
    )
    previous_slug = models.CharField(
        max_length=48,
        blank=True,
        default='',
        help_text="Previously active URL slug before the most recent change.",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='portal_config_updates',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Admin Portal Configuration'
        verbose_name_plural = 'Admin Portal Configuration'

    def __str__(self):
        return f"Admin Portal URL: /{self.admin_slug}/"

    @classmethod
    def get_solo(cls):
        from .portal_config import get_default_admin_slug

        obj, _ = cls.objects.get_or_create(
            pk=1,
            defaults={'admin_slug': get_default_admin_slug()},
        )
        return obj


class AdminPortalSlugHistory(models.Model):
    """
    Immutable audit log recording every change to the admin portal URL slug.
    """

    old_slug = models.CharField(max_length=48)
    new_slug = models.CharField(max_length=48)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='portal_slug_changes',
    )
    changed_from_ip = models.GenericIPAddressField(null=True, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Admin URL Audit Log'
        verbose_name_plural = 'Admin URL Audit Logs'
        ordering = ['-changed_at']

    def __str__(self):
        return f"/{self.old_slug}/ -> /{self.new_slug}/ ({self.changed_at:%Y-%m-%d %H:%M})"


class AdminLoginAttempt(models.Model):
    """
    Database-backed rate limiter for admin portal logins, keyed by client IP and
    attempted email so stateless scripts cannot bypass lockouts by clearing cookies.
    """

    ip_address = models.CharField(max_length=45, db_index=True)
    email = models.CharField(max_length=254, db_index=True)
    failed_attempts = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True, db_index=True)
    last_attempt_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Admin Login Attempt'
        verbose_name_plural = 'Admin Login Attempts'
        constraints = [
            models.UniqueConstraint(
                fields=['ip_address', 'email'],
                name='uniq_admin_login_attempt_ip_email',
            )
        ]

    def __str__(self):
        return f"{self.ip_address} ({self.email}) - {self.failed_attempts} failed"
