from datetime import timedelta
import ipaddress
import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from .models import AdminLoginAttempt

logger = logging.getLogger(__name__)

MAX_IP_FAILED_ATTEMPTS = 5
MAX_EMAIL_FAILED_ATTEMPTS = 15
LOCKOUT_DURATION_SECONDS = 900  # 15 minutes
IP_BUCKET_EMAIL = '__ip__'
GLOBAL_BUCKET_IP = '__global__'


def _parse_valid_ip(raw_ip):
    if not raw_ip:
        return None
    try:
        return str(ipaddress.ip_address(raw_ip.strip()))
    except ValueError:
        return None


def get_trusted_client_ip(request):
    """
    Extract client IP safely without trusting client-spoofed leftmost X-Forwarded-For entries.
    Prefers the rightmost valid non-loopback IP appended by the edge proxy, falling back to REMOTE_ADDR.
    """
    forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded_for:
        parts = [p.strip() for p in forwarded_for.split(',') if p.strip()]
        for candidate in reversed(parts):
            parsed = _parse_valid_ip(candidate)
            if parsed and not ipaddress.ip_address(parsed).is_loopback:
                return parsed
        for candidate in reversed(parts):
            parsed = _parse_valid_ip(candidate)
            if parsed:
                return parsed

    remote_ip = _parse_valid_ip(request.META.get('REMOTE_ADDR', ''))
    return remote_ip or '0.0.0.0'


def check_admin_login_lockout(ip_address, email=''):
    """
    Check whether the requesting IP or target admin email is currently locked out.
    Returns (is_locked, remaining_seconds).
    """
    now = timezone.now()
    buckets = [(ip_address, IP_BUCKET_EMAIL)]
    normalized_email = (email or '').strip().lower()
    if normalized_email:
        buckets.append((GLOBAL_BUCKET_IP, normalized_email))

    max_remaining = 0
    for bucket_ip, bucket_email in buckets:
        record = AdminLoginAttempt.objects.filter(
            ip_address=bucket_ip,
            email=bucket_email,
            locked_until__gt=now,
        ).first()
        if record:
            remaining = int((record.locked_until - now).total_seconds())
            if remaining > max_remaining:
                max_remaining = max(remaining, 1)

    return (max_remaining > 0), max_remaining


def _increment_bucket(ip_address, email, threshold, now):
    record, _ = AdminLoginAttempt.objects.select_for_update().get_or_create(
        ip_address=ip_address,
        email=email,
        defaults={'failed_attempts': 0},
    )
    if record.locked_until and record.locked_until <= now:
        record.locked_until = None
        record.failed_attempts = 0

    record.failed_attempts += 1
    newly_locked = False
    if record.failed_attempts >= threshold:
        record.locked_until = now + timedelta(seconds=LOCKOUT_DURATION_SECONDS)
        record.failed_attempts = 0
        newly_locked = True

    record.save(update_fields=['failed_attempts', 'locked_until', 'last_attempt_at'])
    return newly_locked


def _send_lockout_alert(ip_address, email):
    logger.warning(
        "Admin portal login lockout triggered for IP=%s target_email=%s",
        ip_address,
        email or '<unknown>',
    )
    if not email:
        return
    admin_exists = User.objects.filter(
        email=email,
        is_active=True,
    ).filter(is_staff=True).exists() or User.objects.filter(
        email=email,
        is_active=True,
        is_superuser=True,
    ).exists()
    if not admin_exists:
        return

    send_mail(
        subject="Security Alert: Repeated Failed Admin Login Attempts on AvailSmart",
        message=(
            f"Repeated failed login attempts were detected on the AvailSmart Admin Portal.\n\n"
            f"Source IP: {ip_address}\n"
            f"Target Account: {email}\n"
            f"Action Taken: Blocked for {LOCKOUT_DURATION_SECONDS // 60} minutes.\n\n"
            f"If this was not you, sign in and rotate your admin URL and password immediately."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
        fail_silently=True,
    )


def record_admin_login_failure(ip_address, email=''):
    """
    Record a failed admin portal authentication attempt in the database across
    both the source IP bucket and target email bucket.
    Returns (newly_locked, lockout_seconds).
    """
    now = timezone.now()
    normalized_email = (email or '').strip().lower()

    with transaction.atomic():
        ip_locked = _increment_bucket(ip_address, IP_BUCKET_EMAIL, MAX_IP_FAILED_ATTEMPTS, now)
        email_locked = False
        if normalized_email:
            email_locked = _increment_bucket(GLOBAL_BUCKET_IP, normalized_email, MAX_EMAIL_FAILED_ATTEMPTS, now)

    if ip_locked or email_locked:
        _send_lockout_alert(ip_address, normalized_email)
        return True, LOCKOUT_DURATION_SECONDS

    return False, 0


def clear_admin_login_failures(ip_address, email=''):
    """Reset failed attempt counters after a verified admin sign-in."""
    AdminLoginAttempt.objects.filter(ip_address=ip_address, email=IP_BUCKET_EMAIL).delete()
    normalized_email = (email or '').strip().lower()
    if normalized_email:
        AdminLoginAttempt.objects.filter(ip_address=GLOBAL_BUCKET_IP, email=normalized_email).delete()
