from io import StringIO
from pathlib import Path
import re

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import HttpResponse
from django.template.loader import get_template
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import clear_url_caches, reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import User
from availsmart.middleware import DualSessionMiddleware, is_admin_portal_path
from availsmart.urlconf_loader import _URLCONF_CACHE, _URLCONF_LOCK, sync_root_urlconf
from dashboard.models import AdminPortalConfig, AdminPortalSlugHistory, AdminLoginAttempt


class DynamicAdminPortalURLTests(TestCase):
    def setUp(self):
        self.password = 'SuperAdmin@123'
        self.superuser = User.objects.create_superuser(
            email='super@availsmart.in',
            name='Super Admin',
            password=self.password,
        )
        self.staff_user = User.objects.create_user(
            email='staff@availsmart.in',
            name='Staff Only',
            password=self.password,
            is_staff=True,
            is_superuser=False,
        )
        self.customer = User.objects.create_user(
            email='buyer@availsmart.in',
            name='Normal Buyer',
            password=self.password,
        )
        AdminPortalConfig.objects.update_or_create(
            pk=1,
            defaults={'admin_slug': 'benzo', 'previous_slug': ''},
        )
        sync_root_urlconf('benzo')

    def tearDown(self):
        AdminPortalConfig.objects.update_or_create(
            pk=1,
            defaults={'admin_slug': 'benzo', 'previous_slug': ''},
        )
        sync_root_urlconf('benzo')
        super().tearDown()

    def _login_portal(self, client, slug, email, password, next_path=''):
        url = f'/{slug}/login/'
        if next_path:
            url = f'{url}?next={next_path}'
        return client.post(url, {'email': email, 'password': password})

    def test_default_portal_url_serves_benzo_and_404s_access(self):
        resp_benzo = self.client.get('/benzo/')
        self.assertRedirects(resp_benzo, '/benzo/login/?next=/benzo/')

        resp_access = self.client.get('/access/')
        self.assertEqual(resp_access.status_code, 404)

        robots_resp = self.client.get('/robots.txt')
        self.assertEqual(robots_resp.status_code, 200)
        robots_text = robots_resp.content.decode()
        self.assertNotIn('/benzo/', robots_text)
        self.assertNotIn('/access/', robots_text)

    def test_portal_settings_page_separates_url_form_from_password_form_and_loads_eye_toggle(self):
        self._login_portal(self.client, 'benzo', self.superuser.email, self.password)

        dash_res = self.client.get('/benzo/')
        self.assertEqual(dash_res.status_code, 200)
        self.assertContains(dash_res, 'Change Admin URL')
        self.assertContains(dash_res, '/benzo/portal-settings/')

        settings_res = self.client.get('/benzo/portal-settings/')
        self.assertEqual(settings_res.status_code, 200)
        html = settings_res.content.decode()
        self.assertIn('password-toggle.js', html)
        self.assertEqual(html.count('data-password-toggle-btn'), 3)

        # Ensure the URL update <form> stays completely free of password inputs (prevents Chrome autofill)
        url_form_match = re.search(
            r'<form[^>]*>.*?<input type="hidden" name="action" value="update_url">.*?</form>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(url_form_match)
        self.assertNotIn('type="password"', url_form_match.group(0))
        self.assertContains(settings_res, 'Save &amp; Switch Admin URL')
        self.assertContains(settings_res, 'Update Admin Password')

    def test_switch_url_to_access_disables_old_benzo_immediately(self):
        login_res = self._login_portal(self.client, 'benzo', self.superuser.email, self.password)
        self.assertRedirects(login_res, '/benzo/')

        # Change URL from /benzo/ -> /access/ (testing normalization of '/Access/')
        post_res = self.client.post('/benzo/portal-settings/', {
            'admin_slug': '/Access/',
        })
        self.assertEqual(post_res.status_code, 302)
        self.assertEqual(post_res['Location'], '/access/portal-settings/')

        # Old path cookie must be deleted and new path cookie must be scoped to /access/
        cookie = post_res.cookies.get('benzo_admin_session')
        self.assertIsNotNone(cookie)
        self.assertEqual(cookie['path'], '/access/')

        # Follow to new URL seamlessly while remaining authenticated
        new_settings_res = self.client.get('/access/portal-settings/')
        self.assertEqual(new_settings_res.status_code, 200)
        self.assertEqual(new_settings_res['X-Robots-Tag'], 'noindex, nofollow, noarchive')
        self.assertContains(new_settings_res, '/access/')
        self.assertContains(new_settings_res, 'href="/access/products/"')

        # DB & Audit log updated
        config = AdminPortalConfig.objects.get(pk=1)
        self.assertEqual(config.admin_slug, 'access')
        self.assertEqual(config.previous_slug, 'benzo')
        history = AdminPortalSlugHistory.objects.first()
        self.assertIsNotNone(history)
        self.assertEqual(history.old_slug, 'benzo')
        self.assertEqual(history.new_slug, 'access')
        self.assertEqual(history.changed_by, self.superuser)

        # Old URL and all its subpaths (with and without trailing slash) must return 404
        for obsolete_path in ['/benzo/', '/benzo', '/benzo/login/', '/benzo/products/', '/benzo/portal-settings/']:
            old_res = self.client.get(obsolete_path)
            self.assertEqual(old_res.status_code, 404, f"Expected 404 for {obsolete_path}")

        # New URLs work and reverse() resolves to /access/
        self.assertEqual(reverse('dashboard:index'), '/access/')
        self.assertEqual(self.client.get('/access/').status_code, 200)
        self.assertEqual(self.client.get('/access/products/').status_code, 200)

        # Unauthenticated client visiting new protected route redirects dynamically to /access/login/
        anon_client = Client()
        unauth_res = anon_client.get('/access/products/')
        self.assertRedirects(unauth_res, '/access/login/?next=/access/products/')

        # Logging in with ?next=/access/products/ redirects back to /access/products/
        anon_login = self._login_portal(
            anon_client, 'access', self.superuser.email, self.password, next_path='/access/products/'
        )
        self.assertRedirects(anon_login, '/access/products/')

        # robots.txt must still not leak the new secret slug
        robots_text = anon_client.get('/robots.txt').content.decode()
        self.assertNotIn('/access/', robots_text)
        self.assertNotIn('/benzo/', robots_text)

    def test_full_url_paste_on_same_domain_extracts_slug_and_switches(self):
        self._login_portal(self.client, 'benzo', self.superuser.email, self.password)

        post_res = self.client.post('/benzo/portal-settings/', {
            'admin_slug': 'https://availsmart.in/vault24/',
        })
        self.assertEqual(post_res.status_code, 302)
        self.assertEqual(post_res['Location'], '/vault24/portal-settings/')
        self.assertEqual(AdminPortalConfig.objects.get(pk=1).admin_slug, 'vault24')
        self.assertEqual(self.client.get('/benzo/').status_code, 404)
        self.assertEqual(self.client.get('/vault24/').status_code, 200)

    def test_multi_worker_stale_root_urlconf_still_routes_via_middleware(self):
        """
        Simulate another Gunicorn worker whose ROOT_URLCONF was booted on 'benzo'
        and never received an in-process save signal when Worker 1 updated DB to 'access'.
        """
        AdminPortalConfig.objects.filter(pk=1).update(admin_slug='access', previous_slug='benzo')
        sync_root_urlconf('benzo')
        with _URLCONF_LOCK:
            _URLCONF_CACHE.clear()
        clear_url_caches()

        guest = Client()
        self.assertEqual(guest.get('/benzo/').status_code, 404)
        self.assertRedirects(guest.get('/access/'), '/access/login/?next=/access/')

    def test_segment_boundary_prevents_accessories_collision(self):
        AdminPortalConfig.objects.filter(pk=1).update(admin_slug='access')
        self.assertTrue(is_admin_portal_path('/access', 'access'))
        self.assertTrue(is_admin_portal_path('/access/', 'access'))
        self.assertTrue(is_admin_portal_path('/access/products/', 'access'))
        self.assertFalse(is_admin_portal_path('/accessories/', 'access'))
        self.assertFalse(is_admin_portal_path('/access-policy/', 'access'))

        rf = RequestFactory()
        mw = DualSessionMiddleware(lambda r: HttpResponse('OK'))
        req_admin = rf.get('/access/')
        req_store = rf.get('/accessories/')
        self.assertEqual(mw._get_cookie_config(req_admin), ('benzo_admin_session', '/access/'))
        self.assertEqual(mw._get_cookie_config(req_store), ('avail_smart_session', '/'))

    def test_validation_rejects_reserved_invalid_and_external_urls(self):
        self._login_portal(self.client, 'benzo', self.superuser.email, self.password)

        bad_slugs = [
            '', 'ab', 'a/b', 'https://evil.com/access', 'https://availsmart.in/access?x=1',
            'access#top', 'bad slug', '-bad', 'bad-', 'benzo@avails.com',
            'benzo', 'cart', 'accounts', 'static', 'media', 'catalog', 'orders',
            'checkout', 'django-admin', 'admin', 'healthz', 'robots.txt', 'sitemap.xml',
        ]
        for bad in bad_slugs:
            res = self.client.post('/benzo/portal-settings/', {'admin_slug': bad})
            self.assertEqual(res.status_code, 200, f"Slug {bad!r} should fail validation")
            self.assertEqual(AdminPortalConfig.objects.get(pk=1).admin_slug, 'benzo')

    def test_non_superuser_staff_can_change_own_password_but_cannot_change_portal_url(self):
        staff_client = Client()
        self._login_portal(staff_client, 'benzo', self.staff_user.email, self.password)

        dash_res = staff_client.get('/benzo/')
        self.assertEqual(dash_res.status_code, 200)
        self.assertContains(dash_res, 'Change Password')

        get_res = staff_client.get('/benzo/portal-settings/')
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, 'Change Admin Login Password')
        self.assertNotContains(get_res, 'Change Admin Portal URL')

        post_res = staff_client.post('/benzo/portal-settings/', {'action': 'update_url', 'admin_slug': 'hacked'})
        self.assertRedirects(post_res, '/benzo/')
        self.assertEqual(AdminPortalConfig.objects.get(pk=1).admin_slug, 'benzo')

        new_staff_pw = 'StaffStrong#2026'
        pw_res = staff_client.post('/benzo/portal-settings/', {
            'action': 'change_password',
            'old_password': self.password,
            'new_password1': new_staff_pw,
            'new_password2': new_staff_pw,
        })
        self.assertRedirects(pw_res, '/benzo/portal-settings/')
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.check_password(new_staff_pw))

    def test_admin_password_change_encrypts_in_db_keeps_current_session_and_invalidates_other_session(self):
        # Simulate two separate logged-in sessions for the same admin
        client_a = Client()
        client_b = Client()
        self._login_portal(client_a, 'benzo', self.superuser.email, self.password)
        self._login_portal(client_b, 'benzo', self.superuser.email, self.password)
        self.assertEqual(client_b.get('/benzo/').status_code, 200)

        new_pw = 'AvailsVault#9988'
        res = client_a.post('/benzo/portal-settings/', {
            'action': 'change_password',
            'old_password': self.password,
            'new_password1': new_pw,
            'new_password2': new_pw,
        })
        self.assertRedirects(res, '/benzo/portal-settings/')

        # DB must store PBKDF2-SHA256 hash (not plaintext) and validate new password only
        self.superuser.refresh_from_db()
        self.assertTrue(self.superuser.password.startswith('pbkdf2_sha256$'))
        self.assertNotIn(new_pw, self.superuser.password)
        self.assertTrue(self.superuser.check_password(new_pw))
        self.assertFalse(self.superuser.check_password(self.password))

        # Current session stays logged in via update_session_auth_hash
        self.assertEqual(client_a.get('/benzo/').status_code, 200)

        # Older session on Client B must be automatically invalidated
        self.assertRedirects(client_b.get('/benzo/'), '/benzo/login/?next=/benzo/')

        # Fresh login: old password rejected, new password accepted
        fresh_client = Client()
        bad_login = self._login_portal(fresh_client, 'benzo', self.superuser.email, self.password)
        self.assertEqual(bad_login.status_code, 200)
        self.assertContains(bad_login, 'Invalid administrative credentials')

        good_login = self._login_portal(fresh_client, 'benzo', self.superuser.email, new_pw)
        self.assertRedirects(good_login, '/benzo/')

    def test_admin_password_change_validation_rejects_bad_inputs(self):
        self._login_portal(self.client, 'benzo', self.superuser.email, self.password)

        invalid_payloads = [
            {'old_password': 'WrongPassword!', 'new_password1': 'Strong#2026', 'new_password2': 'Strong#2026'},
            {'old_password': self.password, 'new_password1': 'Strong#2026', 'new_password2': 'Mismatch#2026'},
            {'old_password': self.password, 'new_password1': self.password, 'new_password2': self.password},
            {'old_password': self.password, 'new_password1': '123456', 'new_password2': '123456'},
            {'old_password': self.password, 'new_password1': 'password', 'new_password2': 'password'},
        ]
        for payload in invalid_payloads:
            payload['action'] = 'change_password'
            res = self.client.post('/benzo/portal-settings/', payload)
            self.assertEqual(res.status_code, 200)
            self.superuser.refresh_from_db()
            self.assertTrue(self.superuser.check_password(self.password))

    def test_management_command_show_and_set(self):
        out = StringIO()
        call_command('admin_url', show=True, stdout=out)
        self.assertIn('/benzo/', out.getvalue())

        out2 = StringIO()
        call_command('admin_url', set='vault99', stdout=out2)
        self.assertIn('/vault99/', out2.getvalue())

        self.assertEqual(self.client.get('/benzo/').status_code, 404)
        self.assertRedirects(self.client.get('/vault99/'), '/vault99/login/?next=/vault99/')

        with self.assertRaises(CommandError):
            call_command('admin_url', set='static', stdout=StringIO())

    def test_all_dashboard_templates_compile_without_multiline_tags(self):
        multiline_tag_re = re.compile(r'\{[%\{][^%\}]*\n[^%\}]*[%\}]\}')
        for folder in ('dashboard', 'accounts'):
            tpl_dir = Path(settings.BASE_DIR) / 'templates' / folder
            for tpl_path in sorted(tpl_dir.rglob('*.html')):
                rel_name = tpl_path.relative_to(Path(settings.BASE_DIR) / 'templates').as_posix()
                content = tpl_path.read_text(encoding='utf-8')
                match = multiline_tag_re.search(content)
                self.assertIsNone(
                    match,
                    f"Multiline Django tag found in {rel_name}: {match.group(0) if match else ''!r}",
                )
                compiled = get_template(rel_name)
                self.assertIsNotNone(compiled)

    def test_password_visibility_toggle_rendered_across_auth_pages(self):
        admin_login = self.client.get('/benzo/login/')
        self.assertEqual(admin_login.status_code, 200)
        self.assertContains(admin_login, 'data-password-toggle')
        self.assertContains(admin_login, 'data-password-toggle-btn')
        self.assertContains(admin_login, 'password-toggle.js')
        self.assertContains(admin_login, 'pr-12')

        user_login = self.client.get('/accounts/login/')
        self.assertEqual(user_login.status_code, 200)
        self.assertContains(user_login, 'data-password-toggle')
        self.assertContains(user_login, 'password-toggle.js')

        user_reg = self.client.get('/accounts/register/')
        self.assertEqual(user_reg.status_code, 200)
        self.assertEqual(user_reg.content.decode().count('data-password-toggle-btn'), 2)

        customer_client = Client()
        customer_client.post('/accounts/login/', {'email': self.customer.email, 'password': self.password})
        profile_res = customer_client.get('/accounts/profile/')
        self.assertEqual(profile_res.status_code, 200)
        self.assertEqual(profile_res.content.decode().count('data-password-toggle-btn'), 3)

    @override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=['availsmart.in', 'testserver', 'localhost', '127.0.0.1'],
        SECURE_SSL_REDIRECT=False,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    def test_forgot_password_blocks_staff_and_never_exposes_reset_link_in_production(self):
        mail.outbox.clear()

        # 1. Customer forgot-password in production must NOT leak reset link in HTML
        cust_res = self.client.post('/accounts/forgot-password/', {'email': self.customer.email})
        self.assertEqual(cust_res.status_code, 200)
        self.assertNotContains(cust_res, 'Click to Reset Password')
        self.assertNotContains(cust_res, '/accounts/reset-password/')
        self.assertEqual(len(mail.outbox), 1)

        # 2. Superuser email on public forgot-password sends ZERO emails and exposes ZERO reset links
        mail.outbox.clear()
        admin_res = self.client.post('/accounts/forgot-password/', {'email': self.superuser.email})
        self.assertEqual(admin_res.status_code, 200)
        self.assertNotContains(admin_res, 'Click to Reset Password')
        self.assertNotContains(admin_res, '/accounts/reset-password/')
        self.assertEqual(len(mail.outbox), 0)

        # 3. Direct reset_password endpoint also refuses staff/superuser tokens
        uidb64 = urlsafe_base64_encode(force_bytes(self.superuser.pk))
        token = default_token_generator.make_token(self.superuser)
        reset_res = self.client.get(f'/accounts/reset-password/{uidb64}/{token}/')
        self.assertRedirects(reset_res, '/accounts/login/')

    @override_settings(ENABLE_DJANGO_ADMIN=False)
    def test_django_admin_disabled_and_hidden_from_robots(self):
        robots_txt = self.client.get('/robots.txt').content.decode()
        self.assertNotIn('/django-admin/', robots_txt)
        self.assertEqual(self.client.get('/django-admin/').status_code, 404)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_admin_login_lockout_cannot_be_bypassed_by_dropping_cookies(self):
        mail.outbox.clear()
        attacker_ip = '198.51.100.77'

        # Simulate stateless Raspberry Pi bot using a fresh cookie-less Client on every attempt
        for i in range(4):
            bot = Client()
            res = bot.post(
                '/benzo/login/',
                {'email': self.superuser.email, 'password': f'WrongPass{i}'},
                REMOTE_ADDR=attacker_ip,
            )
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, 'Invalid administrative credentials')

        # 5th failed attempt triggers DB lockout (429) and dispatches security alert
        bot5 = Client()
        res5 = bot5.post(
            '/benzo/login/',
            {'email': self.superuser.email, 'password': 'WrongPass4'},
            REMOTE_ADDR=attacker_ip,
        )
        self.assertEqual(res5.status_code, 429)
        self.assertContains(res5, 'Portal locked', status_code=429)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.superuser.email, mail.outbox[0].to)

        # 6th attempt from same IP with brand-new Client & even CORRECT password stays locked (429)
        bot6 = Client()
        res6 = bot6.post(
            '/benzo/login/',
            {'email': self.superuser.email, 'password': self.password},
            REMOTE_ADDR=attacker_ip,
        )
        self.assertEqual(res6.status_code, 429)

        # Different legitimate IP is unaffected and can sign in
        legit = Client()
        legit_res = legit.post(
            '/benzo/login/',
            {'email': self.superuser.email, 'password': self.password},
            REMOTE_ADDR='203.0.113.99',
        )
        self.assertRedirects(legit_res, '/benzo/')

    def test_xff_spoofing_rightmost_proxy_ip_prevents_bypass(self):
        real_ip = '198.51.100.88'
        for i in range(5):
            bot = Client()
            res = bot.post(
                '/benzo/login/',
                {'email': self.superuser.email, 'password': f'Guess{i}'},
                HTTP_X_FORWARDED_FOR=f'1.1.1.{i + 1}, {real_ip}',
                REMOTE_ADDR='127.0.0.1',
            )
        self.assertEqual(res.status_code, 429)
        self.assertTrue(AdminLoginAttempt.objects.filter(ip_address=real_ip, locked_until__isnull=False).exists())

    def test_change_password_terminates_session_after_five_wrong_current_passwords(self):
        self._login_portal(self.client, 'benzo', self.superuser.email, self.password)

        for i in range(4):
            res = self.client.post('/benzo/portal-settings/', {
                'action': 'change_password',
                'old_password': f'BadCurrent{i}',
                'new_password1': 'StrongNew#2026',
                'new_password2': 'StrongNew#2026',
            })
            self.assertEqual(res.status_code, 200)

        res5 = self.client.post('/benzo/portal-settings/', {
            'action': 'change_password',
            'old_password': 'BadCurrent4',
            'new_password1': 'StrongNew#2026',
            'new_password2': 'StrongNew#2026',
        })
        self.assertRedirects(res5, '/benzo/login/')
        self.assertRedirects(self.client.get('/benzo/portal-settings/'), '/benzo/login/?next=/benzo/portal-settings/')
