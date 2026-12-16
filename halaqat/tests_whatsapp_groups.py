from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from . import cache_utils
from .models import Circle, Student, Teacher, TeacherAccount, WhatsAppGroupSettings
from .whatsapp_groups import GroupLookupError, fetch_group, membership, validate_invite_link

LINK = 'https://chat.whatsapp.com/AbCdEf1234567890AbCdEf'
LINK2 = 'https://chat.whatsapp.com/ZbCdEf1234567890AbCdEf'


class GroupTests(TestCase):
    def setUp(self):
        for name in ('default', 'memory'):
            caches[name].clear()
        patcher = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        patcher.start(); self.addCleanup(patcher.stop)
        self.admin = get_user_model().objects.create_superuser('groups-admin', password='test')
        self.teacher = get_user_model().objects.create_user('groups-teacher', password='test')
        t = Teacher.objects.create(name='مدرس')
        self.circle = Circle.objects.create(name='حلقة', teacher=t, whatsapp_group_invite=LINK2)
        TeacherAccount.objects.create(user=self.teacher, teacher=t)
        self.s = Student.objects.create(name='طالب', circle=self.circle, phone='0942123456', phone_alt1='0955123456')
        WhatsAppGroupSettings.objects.create(pk=1, general_invite=LINK)
        cache_utils.invalidate_reference()

    def test_invite_urls_are_strict(self):
        validate_invite_link(LINK)
        for value in ('http://chat.whatsapp.com/AbCdEf1234567890AbCdEf', LINK + '?x=y',
                      'https://evil.example/AbCdEf1234567890AbCdEf', LINK + '/other'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                validate_invite_link(value)

    @override_settings(WAHA_RENDER_URL='https://waha.example', WAHA_API_KEY='test')
    @mock.patch('halaqat.whatsapp_groups.requests.get')
    def test_fetch_and_membership_never_confuses_unresolved_lid_with_absence(self, get):
        info = mock.Mock(); info.json.return_value = {'id': '12345@g.us'}
        members = mock.Mock(); members.json.return_value = [
            {'id':'123@lid', 'pn':'963955123456@c.us', 'role':'participant'},
            {'id':'456@lid', 'pn':None, 'role':'participant'}]
        get.side_effect = [info, members]
        result = fetch_group(LINK)
        self.assertFalse(result['complete'])
        self.assertEqual(membership(self.s.phone_entries(), result), 'joined')
        self.assertEqual(membership([{'wa':'963900000000'}], result), 'unknown')
        members.json.return_value = [{'id':'963900000000@c.us', 'role':'participant'}]
        get.side_effect = [info, members]
        self.assertEqual(membership(self.s.phone_entries(), fetch_group(LINK)), 'missing')

    @override_settings(WAHA_RENDER_URL='https://waha.example', WAHA_API_KEY='test')
    @mock.patch('halaqat.whatsapp_groups.requests.get')
    def test_fetch_rejects_malformed_or_failed_data(self, get):
        response = mock.Mock(); response.json.return_value = {'id': 'wrong'}
        get.return_value = response
        with self.assertRaises(GroupLookupError):
            fetch_group(LINK)
        response.json.side_effect = [{'id': '12345@g.us'}, []]
        with self.assertRaises(GroupLookupError):
            fetch_group(LINK)
        self.assertEqual(membership([], None), 'no_phone')
        self.assertEqual(membership([{'wa':'963942123456'}], None), 'unknown')
        response.json.side_effect = [{'id': '12345@g.us'}, [{'id': {'id': {'unexpected': True}}}]]
        self.assertFalse(fetch_group(LINK)['complete'])

    def test_admin_configuration_refresh_and_access_controls(self):
        self.client.force_login(self.teacher)
        self.assertNotEqual(self.client.get(reverse('whatsapp_group_settings')).status_code, 200)
        self.assertEqual(self.client.post(reverse('whatsapp_group_refresh')).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('whatsapp_group_settings')), 'إعداد مجموعات واتساب')
        self.client.post(reverse('whatsapp_group_settings'), {'general_invite':'https://evil.example/a'})
        self.assertEqual(WhatsAppGroupSettings.objects.get(pk=1).general_invite, LINK)
        self.assertContains(self.client.get(reverse('phones_page')), 'غير معروف')
        def fake(link):
            return {'numbers': ['963955123456'] if link == LINK else [], 'complete': True}
        with mock.patch('halaqat.group_views.fetch_group', side_effect=fake):
            self.client.post(reverse('whatsapp_group_refresh'))
        response = self.client.get(reverse('phones_page'))
        self.assertContains(response, 'المجموعة العامة: منضم')
        self.assertContains(response, 'مجموعة الحلقة: غير منضم')
        # Failed refresh invalidates prior cached result; it cannot claim missing.
        with mock.patch('halaqat.group_views.fetch_group', side_effect=GroupLookupError):
            self.client.post(reverse('whatsapp_group_refresh'))
        self.assertNotContains(self.client.get(reverse('phones_page')), 'مجموعة الحلقة: غير منضم')

    def test_legacy_edit_preserves_invite_and_explicit_empty_removes_it(self):
        self.client.force_login(self.admin)
        url = reverse('edit_circle', args=[self.circle.pk])
        data = {'name': 'حلقة', 'teacher': self.circle.teacher_id, 'display_order': '0'}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.circle.refresh_from_db()
        self.assertEqual(self.circle.whatsapp_group_invite, LINK2)
        data['whatsapp_group_invite'] = ''
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.circle.refresh_from_db()
        self.assertEqual(self.circle.whatsapp_group_invite, '')

    def test_invalid_circle_cannot_crash_refresh(self):
        self.client.force_login(self.admin)
        for value in ('9' * 5000, '9999999999999999999999', 'bad'):
            self.assertEqual(self.client.post(reverse('whatsapp_group_refresh'), {'circle': value}).status_code, 302)
