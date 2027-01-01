from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from . import cache_utils
from .models import Circle, Student, Teacher, TeacherAccount, WhatsAppGroupSettings
from .whatsapp_groups import (GroupLookupError, fetch_all_groups, fetch_group, fetch_groups, membership,
                              validate_invite_link)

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
        def fake(links):
            return {link: {'numbers': ['963955123456'] if link == LINK else [], 'complete': True} for link in links}
        with mock.patch('halaqat.group_views.fetch_groups', side_effect=fake):
            self.client.post(reverse('whatsapp_group_refresh'))
        response = self.client.get(reverse('phones_page'))
        self.assertContains(response, 'المجموعة العامة: منضم')
        self.assertContains(response, 'مجموعة الحلقة: غير منضم')
        # Failed refresh invalidates prior cached result; it cannot claim missing.
        with mock.patch('halaqat.group_views.fetch_groups',
                        side_effect=lambda links: {link: GroupLookupError('x') for link in links}):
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


GID = '120363024939300658@g.us'


def _resp(payload, status=200):
    r = mock.Mock(); r.status_code = status; r.json.return_value = payload
    if status >= 400:
        import requests
        err = requests.HTTPError(); err.response = r
        r.raise_for_status.side_effect = err
    return r


@override_settings(WAHA_RENDER_URL='https://waha.example', WAHA_API_KEY='test', WAHA_SESSION='default')
class GroupsSnapshotTests(TestCase):
    """فحص العضوية بطلب `/api/{session}/groups` الواحد وصيغة WAHA الحديثة (lid + phoneNumber)."""

    def setUp(self):
        for name in ('default', 'memory'):
            caches[name].clear()

    @staticmethod
    def group(participants, size=None, gid=GID):
        return {'id': gid, 'subject': 'حلقة', 'size': len(participants) if size is None else size,
                'participants': participants}

    def test_modern_format_is_resolved_and_complete(self):
        people = [{'id': '1@lid', 'phoneNumber': '963942123456@s.whatsapp.net', 'admin': None},
                  {'id': '2@lid', 'phoneNumber': '963955123456@s.whatsapp.net', 'admin': 'admin'}]
        with mock.patch('halaqat.whatsapp_groups.requests.get', return_value=_resp({GID: self.group(people)})) as get:
            groups = fetch_all_groups()
        self.assertEqual(get.call_args[0][0], 'https://waha.example/api/default/groups')
        self.assertEqual(groups[GID]['numbers'], ['963942123456', '963955123456'])
        self.assertTrue(groups[GID]['complete'])

    def test_member_without_phone_or_short_list_is_incomplete_never_missing(self):
        lid_only = [{'id': '1@lid', 'phoneNumber': '963942123456@s.whatsapp.net'},
                    {'id': '2@lid'}, {'id': '3@lid', 'username': 'someone'}]
        short = [{'id': '1@lid', 'phoneNumber': '963942123456@s.whatsapp.net'}]
        payload = {GID: self.group(lid_only),
                   '1203630000000000@g.us': self.group(short, size=5, gid='1203630000000000@g.us')}
        with mock.patch('halaqat.whatsapp_groups.requests.get', return_value=_resp(payload)):
            groups = fetch_all_groups()
        self.assertFalse(groups[GID]['complete'])
        self.assertFalse(groups['1203630000000000@g.us']['complete'])             # العدد المعلن أكبر من المُرجَع
        self.assertEqual(membership([{'wa': '963900000000'}], groups[GID]), 'unknown')
        self.assertEqual(membership([{'wa': '963942123456'}], groups[GID]), 'joined')

    def test_many_invites_use_one_groups_request_and_cached_join_info(self):
        people = [{'id': '1@lid', 'phoneNumber': '963942123456@s.whatsapp.net'}]
        calls = []

        def get(url, **kw):
            calls.append(url)
            if 'join-info' in url:
                return _resp({'id': GID})
            return _resp({GID: self.group(people)})
        with mock.patch('halaqat.whatsapp_groups.requests.get', side_effect=get):
            first = fetch_groups([LINK, LINK2])
            self.assertEqual(len([c for c in calls if c.endswith('/groups')]), 1)
            self.assertEqual(first[LINK]['numbers'], ['963942123456'])
            calls.clear()
            fetch_groups([LINK])
        self.assertFalse(any('join-info' in c for c in calls))                    # المعرّف محفوظ

    def test_account_not_in_group_is_an_explicit_error(self):
        people = [{'id': '1@lid', 'phoneNumber': '963942123456@s.whatsapp.net'}]

        def get(url, **kw):
            return _resp({'id': GID}) if 'join-info' in url else _resp({'1203630000000001@g.us': self.group(people, gid='1203630000000001@g.us')})
        with mock.patch('halaqat.whatsapp_groups.requests.get', side_effect=get):
            result = fetch_groups([LINK])
        self.assertIsInstance(result[LINK], GroupLookupError)
        self.assertIn('ليس عضواً', str(result[LINK]))

    def test_old_waha_without_groups_endpoint_falls_back_per_invite(self):
        def get(url, **kw):
            if url.endswith('/api/default/groups'):
                return _resp({}, status=404)
            if 'join-info' in url:
                return _resp({'id': GID})
            return _resp([{'id': '963942123456@c.us', 'role': 'participant'}])
        with mock.patch('halaqat.whatsapp_groups.requests.get', side_effect=get):
            result = fetch_groups([LINK])
        self.assertEqual(result[LINK], {'numbers': ['963942123456'], 'complete': True})

    def test_network_or_key_failure_is_reported_for_every_invite_once(self):
        with mock.patch('halaqat.whatsapp_groups.requests.get', return_value=_resp({}, status=401)) as get:
            result = fetch_groups([LINK, LINK2])
        self.assertEqual(get.call_count, 1)
        self.assertTrue(all(isinstance(v, GroupLookupError) and 'WAHA_API_KEY' in str(v) for v in result.values()))
