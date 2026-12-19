"""الواجهة الموحَّدة /api/app/v1/ للأدوار: إداري ومطوّر، إداري، أستاذ، أستاذ يضيف السبر (+ المشاهد)."""
import json
import re
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.utils import timezone

from . import app_api, permissions as P, roles
from .models import (Attendance, Circle, Recitation, Sabr, Student, Teacher, TeacherAccount)
from .tests_permissions import make_users

BASE = '/api/app/v1/'


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])   # أسرع في الاختبار فقط
class ApiCase(TestCase):
    def setUp(self):
        for name in ('default', 'memory'):
            caches[name].clear()
        p = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.u = make_users()
        self.tokens = {}

    def token(self, who):
        if who not in self.tokens:
            r = self.client.post(BASE + 'auth/login/', json.dumps({'username': self.u[who].username, 'password': 'pw'}),
                                 content_type='application/json')
            self.assertEqual(r.status_code, 200, (who, r.content))
            self.tokens[who] = r.json()['token']
        return self.tokens[who]

    def call(self, who, method, path, data=None):
        kw = {'HTTP_AUTHORIZATION': 'Bearer ' + self.token(who)} if who else {}
        if method == 'GET':
            return self.client.get(BASE + path, data or {}, **kw)
        return self.client.post(BASE + path, json.dumps(data or {}), content_type='application/json', **kw)


class AuthTests(ApiCase):
    def test_login_returns_role_and_capabilities_for_every_role(self):
        expect = {'dev': P.ROLE_DEVELOPER, 'admin': P.ROLE_ADMIN, 'teacher': P.ROLE_TEACHER,
                  'teacher_sabr': P.ROLE_TEACHER_SABR, 'viewer': P.ROLE_VIEWER}
        for who, role in expect.items():
            r = self.client.post(BASE + 'auth/login/', json.dumps({'username': self.u[who].username, 'password': 'pw'}),
                                 content_type='application/json')
            body = r.json()
            self.assertTrue(body['ok'], (who, body))
            self.assertEqual(body['user']['role'], role)
            self.assertEqual(set(body['user']['capabilities']), set(P.capabilities_of_role(role)))

    def test_bad_credentials_unlinked_and_inactive(self):
        post = lambda u, p: self.client.post(BASE + 'auth/login/', json.dumps({'username': u, 'password': p}),
                                             content_type='application/json')
        self.assertEqual(post('adm', 'wrong').status_code, 401)
        ghost = User.objects.create_user('ghost', password='pw')
        ghost.groups.add(Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0])
        self.assertEqual(post('ghost', 'pw').status_code, 403)
        self.u['admin'].is_active = False
        self.u['admin'].save()
        self.assertEqual(post('adm', 'pw').status_code, 401)

    def test_endpoints_require_a_valid_token(self):
        self.assertEqual(self.client.get(BASE + 'me/').status_code, 401)
        self.assertEqual(self.client.get(BASE + 'me/', HTTP_AUTHORIZATION='Bearer junk.junk').status_code, 401)
        self.assertEqual(self.client.get(BASE + 'ping/').status_code, 200)

    def test_me_features_follow_capabilities(self):
        feats = {w: set(self.call(w, 'GET', 'me/').json()['features']) for w in
                 ('dev', 'admin', 'teacher', 'teacher_sabr', 'viewer')}
        self.assertIn('developer', feats['dev'])
        self.assertIn('accounts', feats['dev'])
        self.assertNotIn('developer', feats['admin'])
        self.assertIn('manage', feats['admin'])
        self.assertNotIn('manage', feats['teacher'])
        self.assertEqual(feats['viewer'], {'sabr', 'stats', 'students'})

    def test_role_changes_apply_to_existing_token(self):
        t = self.token('teacher')
        acc = TeacherAccount.objects.get(user=self.u['teacher'])
        acc.can_add_sabr = True
        acc.save()
        r = self.client.get(BASE + 'me/', HTTP_AUTHORIZATION='Bearer ' + t)
        self.assertEqual(r.json()['user']['role'], P.ROLE_TEACHER_SABR)

    def test_password_change_revokes_tokens(self):
        t = self.token('admin')
        self.u['admin'].set_password('new-pass')
        self.u['admin'].save()
        self.assertEqual(self.client.get(BASE + 'me/', HTTP_AUTHORIZATION='Bearer ' + t).status_code, 401)

    def test_cors_preflight(self):
        r = self.client.options(BASE + 'circles/', HTTP_ORIGIN='http://localhost:5000')
        self.assertEqual(r.status_code, 204)
        self.assertIn('Authorization', r['Access-Control-Allow-Headers'])


class CapabilityMatrixTests(ApiCase):
    """كل مسار × كل دور: المحظور 403 دائماً، والمسموح لا يعطي 401/403/405 ولا خطأ خادم."""

    SKIP_ALLOWED = ('developer/migrate/', 'developer/cache/refresh/', 'developer/ai/', 'developer/backup/')

    def url(self, pattern):
        return re.sub(r'<(?:\w+:)?\w+>', '999999', pattern)

    def test_every_route_for_every_role(self):
        checked = 0
        for r in app_api.ROUTES:
            if r['public']:
                continue
            for who, role in (('dev', P.ROLE_DEVELOPER), ('admin', P.ROLE_ADMIN), ('teacher', P.ROLE_TEACHER),
                              ('teacher_sabr', P.ROLE_TEACHER_SABR), ('viewer', P.ROLE_VIEWER)):
                allowed = r['cap'] is None or r['cap'] in P.capabilities_of_role(role)
                if allowed and r['path'].startswith(self.SKIP_ALLOWED):
                    continue
                resp = self.call(who, r['method'], self.url(r['path']), {})
                with self.subTest(route=r['path'], role=who):
                    if allowed:
                        self.assertNotIn(resp.status_code, (401, 403, 405), resp.content[:200])
                        self.assertLess(resp.status_code, 500, resp.content[:300])
                    else:
                        self.assertEqual(resp.status_code, 403, resp.content[:200])
                checked += 1
        self.assertGreater(checked, 150)

    def test_wrong_http_method_is_rejected(self):
        self.assertEqual(self.client.post(BASE + 'circles/', '{}', content_type='application/json',
                                          HTTP_AUTHORIZATION='Bearer ' + self.token('admin')).status_code, 405)


class TeacherScopeTests(ApiCase):
    def test_teacher_sees_only_own_circle_everywhere(self):
        u = self.u
        circles = self.call('teacher', 'GET', 'circles/').json()['circles']
        self.assertEqual([c['id'] for c in circles], [u['c1'].id])
        self.assertEqual(self.call('teacher', 'GET', f'circles/{u["c1"].id}/day/').status_code, 200)
        self.assertEqual(self.call('teacher', 'GET', f'circles/{u["c2"].id}/day/').status_code, 403)
        listing = self.call('teacher', 'GET', 'students/').json()
        self.assertEqual([s['id'] for s in listing['students']], [u['s1'].id])
        self.assertEqual(self.call('teacher', 'GET', f'students/{u["s2"].id}/').status_code, 403)
        self.assertEqual(self.call('admin', 'GET', 'circles/').json()['circles'].__len__(), 2)

    def test_teacher_attendance_in_own_circle_only(self):
        u = self.u
        day = timezone.localdate().isoformat()
        ok = self.call('teacher', 'POST', f'circles/{u["c1"].id}/attendance/',
                       {'date': day, 'records': [{'student_id': u['s1'].id, 'status': 'late'}]})
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(Attendance.objects.get(student=u['s1']).status, 'late')
        denied = self.call('teacher', 'POST', f'circles/{u["c2"].id}/attendance/',
                           {'date': day, 'records': [{'student_id': u['s2'].id, 'status': 'present'}]})
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(Attendance.objects.filter(student=u['s2']).exists())

    def test_admin_records_attendance_for_any_circle_but_viewer_cannot(self):
        u = self.u
        day = timezone.localdate().isoformat()
        body = {'date': day, 'records': [{'student_id': u['s2'].id, 'status': 'present'}]}
        self.assertEqual(self.call('admin', 'POST', f'circles/{u["c2"].id}/attendance/', body).status_code, 200)
        self.assertEqual(self.call('viewer', 'POST', f'circles/{u["c2"].id}/attendance/', body).status_code, 403)

    def test_recitation_rules_and_scope(self):
        u = self.u
        add = lambda who, sid, **kw: self.call(who, 'POST', 'recitations/add/',
                                               dict({'student_id': sid, 'kind': 'new', 'mode': 'pages'}, **kw))
        self.assertEqual(add('teacher', u['s1'].id, from_page=1, to_page=2).status_code, 200)
        again = add('teacher', u['s1'].id, from_page=2, to_page=2)                 # تكرار صفحة حُفظت
        self.assertEqual(again.status_code, 400)
        self.assertEqual(add('teacher', u['s1'].id, from_page=3, to_page=3, fraction=2).status_code, 200)   # نصف صفحة
        self.assertEqual(add('teacher', u['s1'].id, from_page=4, to_page=4).status_code, 400)              # أكمل الصفحة 3
        self.assertEqual(add('teacher', u['s2'].id, from_page=1, to_page=1).status_code, 403)              # طالب غيره
        self.assertEqual(add('admin', u['s2'].id, from_page=1, to_page=1).status_code, 200)                # الإداري لأي طالب
        self.assertEqual(add('viewer', u['s1'].id, from_page=9, to_page=9).status_code, 403)
        listing = self.call('teacher', 'GET', f'students/{u["s1"].id}/recitations/').json()
        self.assertEqual(len(listing['recitations']), 2)

    def test_absentees_are_scoped(self):
        u = self.u
        for s in (u['s1'], u['s2']):
            Attendance.objects.create(student=s, date=timezone.localdate(), status='absent')
        names = lambda who: sorted(st['id'] for g in self.call(who, 'GET', 'absentees/').json()['absent']
                                   for st in g['students'])
        self.assertEqual(names('teacher'), [u['s1'].id])
        self.assertEqual(names('admin'), sorted([u['s1'].id, u['s2'].id]))
        self.assertEqual(self.call('teacher', 'GET', 'absentees/', {'circle_id': u['c2'].id}).status_code, 403)

    def test_student_search_phones_and_status(self):
        u = self.u
        Student.objects.filter(pk=u['s1'].pk).update(phone='0501234567')
        row = self.call('teacher', 'GET', 'students/', {'q': 'طالب١'}).json()['students'][0]
        self.assertEqual(row['phones'][0]['number'], '0501234567')            # الأستاذ يرى أرقام طلابه
        v = self.call('viewer', 'GET', 'students/').json()['students']
        self.assertEqual(len(v), 2)
        self.assertTrue(all('phones' not in s for s in v))                    # المشاهد بلا أرقام
        self.assertEqual(self.call('teacher', 'GET', 'students/', {'status': 'withdrawn'}).status_code, 403)
        self.assertEqual(self.call('admin', 'GET', 'students/', {'status': 'withdrawn'}).status_code, 200)

    def test_student_detail_shape(self):
        u = self.u
        Attendance.objects.create(student=u['s1'], date=timezone.localdate(), status='present')
        d = self.call('teacher', 'GET', f'students/{u["s1"].id}/').json()
        self.assertEqual(d['attendance']['present'], 1)
        self.assertEqual(d['attendance']['rate_30'], 100)
        self.assertIn('recitation', d)
        self.assertIsNotNone(d['sabr'])                       # الأستاذ يطّلع على السبر
        v = self.call('viewer', 'GET', f'students/{u["s1"].id}/').json()
        self.assertNotIn('phones', v['student'])

    def test_teacher_edits_own_student_but_cannot_move_him(self):
        u = self.u
        r = self.call('teacher', 'POST', f'students/{u["s1"].id}/update/',
                      {'name': 'اسم جديد', 'circle': u['c2'].id, 'phone': '0555'})
        self.assertEqual(r.status_code, 200, r.content)
        s = Student.objects.get(pk=u['s1'].pk)
        self.assertEqual((s.name, s.circle_id, s.phone), ('اسم جديد', u['c1'].id, '0555'))
        self.assertEqual(self.call('teacher', 'POST', f'students/{u["s2"].id}/update/', {'name': 'x'}).status_code, 403)

    def test_partial_update_keeps_other_fields(self):
        u = self.u
        Student.objects.filter(pk=u['s1'].pk).update(phone='0509999999', notes='ملاحظة')
        self.call('admin', 'POST', f'students/{u["s1"].id}/update/', {'name': 'تغيير الاسم فقط'})
        s = Student.objects.get(pk=u['s1'].pk)
        self.assertEqual((s.name, s.phone, s.notes, s.circle_id), ('تغيير الاسم فقط', '0509999999', 'ملاحظة', u['c1'].id))


class SabrRoleTests(ApiCase):
    def add(self, who, sid, **body):
        return self.call(who, 'POST', f'students/{sid}/sabr/add/', body)

    def test_plain_teacher_reads_but_cannot_write(self):
        u = self.u
        self.assertEqual(self.call('teacher', 'GET', f'students/{u["s1"].id}/sabr/').status_code, 200)
        self.assertEqual(self.add('teacher', u['s1'].id, notes='x').status_code, 403)
        self.assertFalse(Sabr.objects.exists())

    def test_teacher_with_permission_adds_updates_but_cannot_delete(self):
        u = self.u
        r = self.add('teacher_sabr', u['s2'].id, notes='ممتاز')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['total'], 1)
        sid = Sabr.objects.get().id
        up = self.call('teacher_sabr', 'POST', f'sabr/{sid}/update/', {'notes': 'جيد جداً'})
        self.assertEqual(up.status_code, 200)
        self.assertEqual(Sabr.objects.get().notes, 'جيد جداً')
        self.assertEqual(self.call('teacher_sabr', 'POST', f'sabr/{sid}/delete/').status_code, 403)
        self.assertEqual(self.add('teacher_sabr', u['s1'].id, notes='ليس طالبي').status_code, 403)
        self.assertEqual(self.call('teacher_sabr', 'POST', f'sabr/{sid}/update/', {}).status_code, 200)

    def test_future_date_rejected_and_admin_deletes(self):
        u = self.u
        tomorrow = (timezone.localdate() + timezone.timedelta(days=1)).isoformat()
        self.assertEqual(self.add('admin', u['s1'].id, date=tomorrow).status_code, 400)
        self.add('admin', u['s1'].id, notes='a')
        sid = Sabr.objects.get().id
        self.assertEqual(self.call('admin', 'POST', f'sabr/{sid}/delete/').status_code, 200)
        self.assertFalse(Sabr.objects.exists())

    def test_viewer_adds_to_any_student(self):
        self.assertEqual(self.add('viewer', self.u['s1'].id, notes='v').status_code, 200)

    def test_granting_permission_from_app_by_developer_only(self):
        acc = TeacherAccount.objects.get(user=self.u['teacher'])
        self.assertEqual(self.call('admin', 'POST', f'accounts/teachers/{acc.id}/sabr/', {'enabled': True}).status_code, 403)
        self.assertEqual(self.add('teacher', self.u['s1'].id, notes='x').status_code, 403)
        ok = self.call('dev', 'POST', f'accounts/teachers/{acc.id}/sabr/', {'enabled': True})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.add('teacher', self.u['s1'].id, notes='x').status_code, 200)     # نفس التوكن القديم
        self.call('dev', 'POST', f'accounts/teachers/{acc.id}/sabr/', {'enabled': False})
        self.assertEqual(self.add('teacher', self.u['s1'].id, notes='y').status_code, 403)


class AdminManagementTests(ApiCase):
    def test_student_lifecycle(self):
        u = self.u
        waiting = self.call('admin', 'POST', 'students/create/', {'name': 'منتظر'}).json()
        self.assertTrue(waiting['waiting'])
        placed = self.call('admin', 'POST', 'students/create/', {'name': 'موزَّع', 'circle': u['c1'].id,
                                                                  'birth_date': 2012}).json()
        self.assertFalse(placed['waiting'])
        self.assertEqual(placed['student']['age'], timezone.localdate().year - 2012)
        bad = self.call('admin', 'POST', 'students/create/', {'name': 'قديم', 'birth_date': 1800})
        self.assertEqual(bad.status_code, 400)
        sid = placed['student']['id']
        self.assertEqual(self.call('admin', 'POST', 'students/move/', {'student_id': sid, 'circle_id': u['c2'].id}).status_code, 200)
        self.assertEqual(Student.objects.get(pk=sid).circle_id, u['c2'].id)
        self.assertEqual(self.call('admin', 'POST', f'students/{sid}/withdraw/').status_code, 200)
        self.assertIsNotNone(Student.objects.get(pk=sid).withdrawn_at)
        self.assertEqual([s['id'] for s in self.call('admin', 'GET', 'students/withdrawn/').json()['students']], [sid])
        self.assertEqual(self.call('admin', 'POST', 'students/reinstate/', {'student_id': sid, 'circle_id': u['c1'].id}).status_code, 200)
        self.assertIsNone(Student.objects.get(pk=sid).withdrawn_at)
        wid = waiting['student']['id']
        self.assertEqual(self.call('admin', 'POST', 'students/waiting/move/', {'student_id': wid, 'circle_id': u['c1'].id}).status_code, 200)
        self.assertEqual(Student.objects.get(pk=wid).circle_id, u['c1'].id)

    def test_circle_and_teacher_management(self):
        u = self.u
        made = self.call('admin', 'POST', 'circles/create/', {'name': 'حلقة جديدة', 'display_order': 5}).json()
        cid = made['circle']['id']
        self.assertEqual(self.call('admin', 'POST', f'circles/{cid}/update/', {'description': 'وصف'}).status_code, 200)
        c = Circle.objects.get(pk=cid)
        self.assertEqual((c.name, c.description), ('حلقة جديدة', 'وصف'))
        t = self.call('admin', 'POST', 'teachers/create/', {'name': 'أستاذ ٣', 'phone': '0500'}).json()['teacher']
        self.assertEqual(self.call('admin', 'POST', f'circles/{cid}/teacher/', {'teacher_id': t['id'], 'mode': 'permanent'}).status_code, 200)
        self.assertEqual(Circle.objects.get(pk=cid).teacher_id, t['id'])
        self.assertEqual(self.call('admin', 'POST', f'teachers/{t["id"]}/delete/').status_code, 409)   # مرتبط بحلقة
        moved = self.call('admin', 'POST', f'circles/{u["c1"].id}/delete/').json()
        self.assertEqual(moved['students_unassigned'], 1)
        self.assertTrue(Student.objects.filter(pk=u['s1'].pk, circle__isnull=True).exists())   # الطالب باقٍ
        free = self.call('admin', 'POST', 'teachers/create/', {'name': 'حر'}).json()['teacher']['id']
        self.assertEqual(self.call('admin', 'POST', f'teachers/{free}/delete/').status_code, 200)

    def test_teachers_and_staff_cannot_manage(self):
        for who in ('teacher', 'teacher_sabr', 'viewer'):
            for path in ('students/create/', 'circles/create/', 'teachers/create/', 'students/move/'):
                self.assertEqual(self.call(who, 'POST', path, {'name': 'x'}).status_code, 403, (who, path))

    def test_admin_cannot_touch_developer_or_accounts(self):
        for method, path in (('GET', 'accounts/teachers/'), ('GET', 'developer/schema/'),
                             ('POST', 'developer/migrate/'), ('POST', 'developer/backup/telegram/')):
            self.assertEqual(self.call('admin', method, path).status_code, 403, path)
            self.assertEqual(self.call('teacher', method, path).status_code, 403, path)

    def test_developer_tools_and_accounts(self):
        self.assertEqual(self.call('dev', 'GET', 'developer/schema/').status_code, 200)
        accounts = self.call('dev', 'GET', 'accounts/teachers/').json()['accounts']
        self.assertEqual({a['username'] for a in accounts}, {'tch', 'tsb'})
        self.assertTrue(next(a for a in accounts if a['username'] == 'tsb')['can_add_sabr'])
        acc = TeacherAccount.objects.get(user=self.u['teacher'])
        self.token('teacher')                                                       # توكن صالح قبل التعطيل
        self.assertEqual(self.call('dev', 'POST', f'accounts/teachers/{acc.id}/active/', {'enabled': False}).status_code, 200)
        self.assertEqual(self.call('teacher', 'GET', 'me/').status_code, 401)           # عُطّل ⇒ يسقط توكنه
        self.assertEqual(self.call('dev', 'POST', f'accounts/teachers/{acc.id}/password/', {'password': '123'}).status_code, 400)

    def test_assistant_endpoints_for_admins(self):
        meta = self.call('admin', 'GET', 'assistant/meta/').json()['meta']
        self.assertIn('students', meta['fields'])
        Attendance.objects.create(student=self.u['s1'], date=timezone.localdate(), status='present')
        spec = {'subject': 'students', 'group_by': 'circle', 'metrics': ['present'],
                'filters': [{'field': 'teacher_name', 'op': 'contains', 'value': 'أستاذ ١'}]}
        r = self.call('admin', 'POST', 'assistant/run/', {'spec': spec})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['ok'])
        self.assertEqual(self.call('teacher', 'POST', 'assistant/run/', {'spec': spec}).status_code, 403)

    def test_stats_scoped_and_circles_listed(self):
        for who in ('admin', 'teacher', 'viewer'):
            r = self.call(who, 'GET', 'stats/')
            self.assertEqual(r.status_code, 200, (who, r.content[:200]))
            self.assertIn('students_stats', r.json())
        t = self.call('teacher', 'GET', 'stats/').json()
        self.assertEqual([c['id'] for c in t['circles']], [self.u['c1'].id])


class DocsTests(ApiCase):
    def test_every_route_is_documented_with_its_capability(self):
        paths = app_api.openapi_paths()
        self.assertEqual(sum(len(v) for v in paths.values()), len(app_api.ROUTES))
        op = paths['/api/app/v1/students/{student_id}/sabr/add/']['post']
        self.assertIn('sabr.add', op['description'])
        self.assertIn('أستاذ (يضيف السبر)', op['description'])
        self.assertNotIn('أستاذ،', op['description'].split('الأدوار:')[1].replace('أستاذ (يضيف', ''))   # الأستاذ العادي غير مذكور
        self.assertEqual(paths['/api/app/v1/auth/login/']['post']['security'], [])
