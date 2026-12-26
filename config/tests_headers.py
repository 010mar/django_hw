from django.test import TestCase, override_settings
from django.urls import reverse


class SecurityHeadersTests(TestCase):
    def test_login_page_has_security_headers_and_sri(self):
        response = self.client.get(reverse('account_login'))
        self.assertEqual(response.status_code, 200)
        csp = response.headers.get('Content-Security-Policy', '')
        self.assertIn("default-src 'self'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("base-uri 'self'", csp)
        self.assertIn(
            'camera=()', response.headers.get('Permissions-Policy', ''),
        )
        self.assertEqual(
            response.headers.get('X-Content-Type-Options'), 'nosniff',
        )
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')
        html = response.content.decode('utf-8')
        self.assertIn('integrity="sha384-', html)
        self.assertIn('cdn.jsdelivr.net/npm/bootstrap@5.3.3', html)

    def test_security_headers_present_on_redirect(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(
            "default-src 'self'",
            response.headers.get('Content-Security-Policy', ''),
        )
        self.assertIn(
            'microphone=()', response.headers.get('Permissions-Policy', ''),
        )

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
    def test_custom_404_page(self):
        response = self.client.get('/no-such-page/')
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, 'Страница не найдена', status_code=404)
        self.assertContains(response, 'На главную', status_code=404)
