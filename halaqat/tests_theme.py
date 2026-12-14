from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class ThemeTemplateTests(TestCase):
    def test_guest_login_has_accessible_theme_toggle_and_early_theme_script(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, 'data-theme-toggle', count=1)
        self.assertContains(response, 'aria-label="تفعيل الوضع الليلي"')
        self.assertContains(response, 'data-palette-select', count=1)
        for palette in ('navy', 'brown', 'green', 'purple'):
            self.assertContains(response, f'value="{palette}"')
        html = response.content.decode()
        self.assertLess(html.index('halaqat/js/theme.js'), html.index('halaqat/css/theme.css'))

    def test_signed_in_pages_share_a_theme_toggle(self):
        user = get_user_model().objects.create_user('theme-user', password='password')
        self.client.force_login(user)
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'data-theme-toggle', count=1)
        self.assertContains(response, 'aria-pressed="false"')
        self.assertContains(response, 'halaqat/css/theme.css')
        self.assertContains(response, 'data-palette-select', count=1)
