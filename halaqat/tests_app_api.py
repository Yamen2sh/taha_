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
    # مسارات يحجب فيها النطاقُ الأستاذَ (403 مشروع) عن معرّف ليس له، قبل التحقق من وجوده
    SCOPE_403 = ('teachers/<int:teacher_id>/profile/',)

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
                    if allowed and resp.status_code == 403 and r['path'] in self.SCOPE_403 and role in P.SCOPED_ROLES:
                        self.assertIn('ملفه فقط', resp.json()['error'])
                    elif allowed:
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


class CoursesAndTeachersApiTests(ApiCase):
    def make_course(self, teachers, students):
        r = self.call('admin', 'POST', 'courses/create/', {'name': 'دورة التلاوة', 'teachers': teachers, 'students': students})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()['course']['id']

    def test_course_visibility_and_attendance_by_role(self):
        from .models import CourseAttendance
        u = self.u
        cid = self.make_course([u['c1'].teacher_id], [u['s1'].id, u['s2'].id])
        ids = lambda who: [c['id'] for c in self.call(who, 'GET', 'courses/').json()['courses']]
        self.assertEqual(ids('teacher'), [cid])                         # أستاذ الدورة يراها
        self.assertEqual(ids('teacher_sabr'), [])                       # أستاذ آخر لا يراها
        self.assertEqual(ids('admin'), [cid])
        self.assertEqual(self.call('teacher', 'GET', f'courses/{cid}/').status_code, 200)
        self.assertEqual(self.call('teacher_sabr', 'GET', f'courses/{cid}/').status_code, 404)
        day = timezone.localdate().isoformat()
        save = lambda who: self.call(who, 'POST', f'courses/{cid}/attendance/',
                                     {'date': day, 'entity_id': u['s1'].id, 'status': 'present'})
        self.assertEqual(save('teacher').status_code, 200)
        self.assertEqual(CourseAttendance.objects.get().status, 'present')
        self.assertEqual(save('teacher_sabr').status_code, 404)
        self.assertEqual(save('viewer').status_code, 403)
        detail = self.call('teacher', 'GET', f'courses/{cid}/', {'date': day}).json()
        self.assertEqual(detail['counts']['present'], 1)
        self.assertEqual({s['id'] for s in detail['students']}, {u['s1'].id, u['s2'].id})

    def test_course_update_keeps_unsent_fields_and_delete(self):
        u = self.u
        cid = self.make_course([u['c1'].teacher_id], [u['s1'].id])
        self.assertEqual(self.call('admin', 'POST', f'courses/{cid}/update/', {'description': 'وصف جديد'}).status_code, 200)
        from .models import Course
        c = Course.objects.get(pk=cid)
        self.assertEqual((c.description, c.teachers.count(), c.students.count()), ('وصف جديد', 1, 1))
        self.assertEqual(self.call('teacher', 'POST', f'courses/{cid}/delete/').status_code, 403)
        self.assertEqual(self.call('admin', 'POST', f'courses/{cid}/delete/').status_code, 200)
        self.assertFalse(Course.objects.exists())

    def test_general_teacher_attendance_admin_only(self):
        from .models import TeacherDailyAttendance
        free = Teacher.objects.create(name='أستاذ حر')
        day = timezone.localdate().isoformat()
        listing = self.call('admin', 'GET', 'teachers/daily/', {'date': day}).json()['teachers']
        self.assertIn(free.id, [t['id'] for t in listing])
        self.assertNotIn(self.u['c1'].teacher_id, [t['id'] for t in listing])         # المرتبط بحلقة يُتفقَّد من حلقته
        ok = self.call('admin', 'POST', 'teachers/daily/save/', {'date': day, 'entity_id': free.id, 'status': 'present'})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(TeacherDailyAttendance.objects.get().status, 'present')
        self.assertEqual(self.call('teacher', 'POST', 'teachers/daily/save/',
                                   {'date': day, 'entity_id': free.id, 'status': 'present'}).status_code, 403)

    def test_teacher_profile_scope(self):
        from .models import TeacherAttendance
        u = self.u
        TeacherAttendance.objects.create(teacher=u['c1'].teacher, circle=u['c1'], date=timezone.localdate(), status='late')
        own = self.call('teacher', 'GET', f'teachers/{u["c1"].teacher_id}/profile/')
        self.assertEqual(own.status_code, 200, own.content)
        self.assertEqual(own.json()['stats']['late'], 1)
        self.assertEqual(self.call('teacher', 'GET', f'teachers/{u["c2"].teacher_id}/profile/').status_code, 403)
        self.assertEqual(self.call('admin', 'GET', f'teachers/{u["c2"].teacher_id}/profile/').status_code, 200)


class AccountsApiTests(ApiCase):
    def test_developer_creates_links_and_unlinks_teacher_accounts(self):
        free = Teacher.objects.create(name='أستاذ جديد')
        opts = self.call('dev', 'GET', 'accounts/teachers/options/').json()
        self.assertIn(free.id, [t['id'] for t in opts['teachers_without']])
        weak = self.call('dev', 'POST', 'accounts/teachers/create/', {'teacher_id': free.id, 'username': 'newt', 'password': '123'})
        self.assertEqual(weak.status_code, 400)                               # كلمة المرور تخضع لمدققات Django
        ok = self.call('dev', 'POST', 'accounts/teachers/create/',
                       {'teacher_id': free.id, 'username': 'newt', 'password': 'Zx9!kLm2pQ', 'can_add_sabr': True})
        self.assertEqual(ok.status_code, 200, ok.content)
        acc_id = ok.json()['account']['id']
        login = self.client.post(BASE + 'auth/login/', json.dumps({'username': 'newt', 'password': 'Zx9!kLm2pQ'}),
                                 content_type='application/json').json()
        self.assertEqual(login['user']['role'], P.ROLE_TEACHER_SABR)
        dup = self.call('dev', 'POST', 'accounts/teachers/create/',
                        {'teacher_id': Teacher.objects.create(name='آخر').id, 'username': 'newt', 'password': 'Zx9!kLm2pQ'})
        self.assertEqual(dup.status_code, 409)
        self.assertEqual(self.call('dev', 'POST', f'accounts/teachers/{acc_id}/unlink/').status_code, 200)
        relogin = self.client.post(BASE + 'auth/login/', json.dumps({'username': 'newt', 'password': 'Zx9!kLm2pQ'}),
                                   content_type='application/json')
        self.assertEqual(relogin.status_code, 403)                            # غير مربوط ⇒ لا وصول
        user_id = User.objects.get(username='newt').id
        link = self.call('dev', 'POST', 'accounts/teachers/link/', {'user_id': user_id, 'teacher_id': free.id})
        self.assertEqual(link.status_code, 200, link.content)
        self.assertEqual(self.call('dev', 'POST', 'accounts/teachers/link/',
                                   {'user_id': self.u['dev'].id, 'teacher_id': free.id}).status_code, 400)

    def test_non_developers_cannot_create_teacher_accounts(self):
        for who in ('admin', 'teacher', 'viewer'):
            for path in ('accounts/teachers/create/', 'accounts/teachers/link/', 'accounts/teachers/options/'):
                method = 'GET' if path.endswith('options/') else 'POST'
                self.assertEqual(self.call(who, method, path, {}).status_code, 403, (who, path))

    def test_viewer_accounts_managed_by_admins(self):
        bad = self.call('admin', 'POST', 'accounts/viewers/create/', {'username': 'v1', 'password': '123'})
        self.assertEqual(bad.status_code, 400)
        ok = self.call('admin', 'POST', 'accounts/viewers/create/', {'username': 'v1', 'password': 'Zx9!kLm2pQ'})
        self.assertEqual(ok.status_code, 200, ok.content)
        vid = ok.json()['viewer']['id']
        self.assertIn('v1', [v['username'] for v in self.call('admin', 'GET', 'accounts/viewers/').json()['viewers']])
        login = self.client.post(BASE + 'auth/login/', json.dumps({'username': 'v1', 'password': 'Zx9!kLm2pQ'}),
                                 content_type='application/json').json()
        self.assertEqual(login['user']['role'], P.ROLE_VIEWER)
        self.assertEqual(self.call('teacher', 'POST', f'accounts/viewers/{vid}/delete/').status_code, 403)
        self.assertEqual(self.call('admin', 'POST', f'accounts/viewers/{vid}/delete/').status_code, 200)
        self.assertFalse(User.objects.filter(username='v1').exists())
        # لا يُحذف بهذا المسار حساب غير مشاهد
        self.assertEqual(self.call('admin', 'POST', f'accounts/viewers/{self.u["teacher"].id}/delete/').status_code, 404)


class WhatsAppApiTests(ApiCase):
    INVITE = 'https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQrStUv'

    def setUp(self):
        super().setUp()
        from .whatsapp_utils import wa_number
        Circle.objects.filter(pk=self.u['c1'].pk).update(whatsapp_group_invite=self.INVITE)
        Student.objects.filter(pk=self.u['s1'].pk).update(phone='0942123456')
        self.in_group = wa_number('0942123456')
        self.third = Student.objects.create(name='ثالث', circle=self.u['c1'], phone='0955555555')
        self.nophone = Student.objects.create(name='بلا رقم', circle=self.u['c1'])

    def fake_waha(self, participants, join_status=200, part_status=200):
        class R:
            def __init__(s, status, payload):
                s.status_code, s._p = status, payload
            def raise_for_status(s):
                import requests
                if s.status_code >= 400:
                    e = requests.HTTPError(); e.response = s; raise e
            def json(s): return s._p

        def get(url, **kw):
            gid = '120363000000000001@g.us'
            if 'join-info' in url:
                return R(join_status, {'id': gid})
            if url.rstrip('/').endswith('/groups'):                  # الطلب الواحد لكل المجموعات
                return R(part_status, {gid: {'id': gid, 'size': len(participants), 'subject': 'حلقة',
                                             'participants': participants}})
            return R(part_status, participants)
        return mock.patch('halaqat.whatsapp_groups.requests.get', side_effect=get)

    def waha_settings(self):
        from django.test import override_settings
        return override_settings(WAHA_RENDER_URL='https://waha.example', WAHA_API_KEY='k', WAHA_SESSION='default')

    def test_membership_states(self):
        parts = [{'id': 'x@lid', 'pn': self.in_group + '@c.us', 'role': 'participant'}]
        with self.waha_settings(), self.fake_waha(parts):
            chk = self.call('admin', 'POST', 'whatsapp/groups/check/', {'circle_id': self.u['c1'].id}).json()
        self.assertEqual(chk['results'], [{'group': 'حلقة ح١', 'ok': True, 'complete': True, 'members_known': 1}])
        rows = {r['student']['name']: r['circle_group']
                for r in self.call('admin', 'GET', 'whatsapp/groups/status/', {'circle_id': self.u['c1'].id}).json()['rows']}
        self.assertEqual(rows, {'طالب١': 'joined', 'ثالث': 'missing', 'بلا رقم': 'no_phone'})

    def test_modern_waha_phone_number_format_is_recognised(self):
        """WAHA الحديث: id=@lid و phoneNumber=@s.whatsapp.net — كان يُعدّ «غير معروف» خطأً."""
        parts = [{'id': '1@lid', 'phoneNumber': self.in_group + '@s.whatsapp.net', 'admin': None}]
        with self.waha_settings(), self.fake_waha(parts):
            chk = self.call('admin', 'POST', 'whatsapp/groups/check/', {'circle_id': self.u['c1'].id}).json()
        self.assertEqual(chk['results'][0]['complete'], True)
        rows = {r['student']['name']: r['circle_group']
                for r in self.call('admin', 'GET', 'whatsapp/groups/status/', {'circle_id': self.u['c1'].id}).json()['rows']}
        self.assertEqual(rows['طالب١'], 'joined')
        self.assertEqual(rows['ثالث'], 'missing')

    def test_unresolvable_members_make_result_unknown_not_missing(self):
        parts = [{'id': 'a@lid', 'role': 'participant'}]                   # عضو بلا رقم معروف
        with self.waha_settings(), self.fake_waha(parts):
            chk = self.call('admin', 'POST', 'whatsapp/groups/check/', {'circle_id': self.u['c1'].id}).json()
        self.assertIs(chk['results'][0]['complete'], False)
        rows = {r['student']['name']: r['circle_group']
                for r in self.call('admin', 'GET', 'whatsapp/groups/status/', {'circle_id': self.u['c1'].id}).json()['rows']}
        self.assertEqual(rows['طالب١'], 'unknown')                         # لا نجزم بالغياب

    def test_failure_reasons_are_explicit(self):
        with self.waha_settings(), self.fake_waha([], join_status=404):
            r = self.call('admin', 'POST', 'whatsapp/groups/check/', {'circle_id': self.u['c1'].id}).json()
        self.assertFalse(r['results'][0]['ok'])
        self.assertIn('WAHA_SESSION', r['results'][0]['error'])
        r = self.call('admin', 'POST', 'whatsapp/groups/check/', {'circle_id': self.u['c1'].id}).json()   # بلا إعداد
        self.assertIn('غير مهيأة', r['results'][0]['error'])
        no_link = self.call('admin', 'POST', 'whatsapp/groups/check/', {'circle_id': self.u['c2'].id})
        self.assertEqual(no_link.status_code, 400)

    def test_general_invite_validation_and_permissions(self):
        self.assertEqual(self.call('admin', 'POST', 'whatsapp/groups/general/', {'general_invite': 'http://evil.example/x'}).status_code, 400)
        ok = self.call('admin', 'POST', 'whatsapp/groups/general/', {'general_invite': self.INVITE})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.call('admin', 'GET', 'whatsapp/groups/').json()['general_invite'], self.INVITE)
        for who in ('teacher', 'teacher_sabr', 'viewer'):
            self.assertEqual(self.call(who, 'GET', 'whatsapp/groups/').status_code, 403)


class ExportsApiTests(ApiCase):
    def test_attendance_csv_is_scoped_to_the_role(self):
        u = self.u
        for s in (u['s1'], u['s2']):
            Attendance.objects.create(student=s, date=timezone.localdate(), status='present')
        text = lambda who: self.call(who, 'GET', 'exports/attendance.csv').content.decode('utf-8-sig')
        t = self.call('teacher', 'GET', 'exports/attendance.csv')
        self.assertEqual(t.status_code, 200)
        self.assertIn('text/csv', t['Content-Type'])
        self.assertIn('Content-Disposition', t['Access-Control-Expose-Headers'])
        self.assertIn('طالب١', text('teacher'))
        self.assertNotIn('طالب٢', text('teacher'))
        self.assertIn('طالب٢', text('admin'))
        self.assertEqual(self.call('viewer', 'GET', 'exports/attendance.csv').status_code, 403)

    def test_stats_pdf_and_course_csv(self):
        pdf = self.call('admin', 'GET', 'exports/stats.pdf')
        self.assertEqual(pdf.status_code, 200, pdf.content[:200])
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertEqual(self.call('admin', 'GET', 'exports/course-attendance.csv', {'course': 999999}).status_code, 404)


class StudentPhonesApiTests(ApiCase):
    """أرقام الطالب بمعاينة ثم تأكيد (نفس قواعد صفحة الموقع)."""

    def setUp(self):
        super().setUp()
        Student.objects.filter(pk=self.u['s1'].pk).update(phone='0942123456', phone_label='الأب')
        self.sid = self.u['s1'].pk

    def preview(self, who, data, sid=None):
        return self.call(who, 'POST', f'students/{sid or self.sid}/phones/preview/', data)

    def test_list_requires_contacts_capability_and_scope(self):
        r = self.call('admin', 'GET', f'students/{self.sid}/phones/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['phones'][0]['key'], 'primary')
        self.assertEqual(self.call('viewer', 'GET', f'students/{self.sid}/phones/').status_code, 403)
        self.assertEqual(self.call('teacher', 'GET', f'students/{self.u["s2"].pk}/phones/').status_code, 403)

    def test_add_extra_phone_needs_confirm_then_saves(self):
        r = self.preview('admin', {'action': 'add', 'number': '0955111222', 'label': 'الأم'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Student.objects.get(pk=self.sid).extra_phones.count(), 0)     # المعاينة لا تحفظ
        token = r.json()['token']
        done = self.call('admin', 'POST', f'students/{self.sid}/phones/confirm/', {'token': token})
        self.assertEqual(done.status_code, 200, done.content)
        self.assertEqual([p['label'] for p in done.json()['phones']], ['الأب', 'الأم'])
        again = self.call('admin', 'POST', f'students/{self.sid}/phones/confirm/', {'token': token})
        self.assertEqual(again.status_code, 409)                                        # لا إعادة تأكيد

    def test_duplicate_and_invalid_numbers_rejected_at_preview(self):
        self.assertEqual(self.preview('admin', {'action': 'add', 'number': '0942123456'}).status_code, 400)
        self.assertEqual(self.preview('admin', {'action': 'add', 'number': 'abc'}).status_code, 400)
        self.assertEqual(self.preview('admin', {'action': 'nope'}).status_code, 400)
        self.assertEqual(self.preview('admin', {'action': 'move', 'key': 'primary', 'priority': 'x'}).status_code, 400)

    def test_change_between_preview_and_confirm_is_conflict(self):
        token = self.preview('admin', {'action': 'delete', 'key': 'primary'}).json()['token']
        Student.objects.filter(pk=self.sid).update(phone='0999000111')
        r = self.call('admin', 'POST', f'students/{self.sid}/phones/confirm/', {'token': token})
        self.assertEqual(r.status_code, 409)

    def test_token_is_bound_to_user_and_student(self):
        token = self.preview('admin', {'action': 'delete', 'key': 'primary'}).json()['token']
        r = self.call('dev', 'POST', f'students/{self.sid}/phones/confirm/', {'token': token})
        self.assertEqual(r.status_code, 400)
        other = self.call('admin', 'POST', f'students/{self.u["s2"].pk}/phones/confirm/', {'token': token})
        self.assertEqual(other.status_code, 400)

    def test_teacher_edits_own_students_only(self):
        ok = self.preview('teacher', {'action': 'edit', 'key': 'primary', 'number': '0942999888', 'label': 'الجد'})
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(self.preview('teacher', {'action': 'add', 'number': '0955111222'},
                                      sid=self.u['s2'].pk).status_code, 403)
        self.assertEqual(self.preview('viewer', {'action': 'add', 'number': '0955111222'}).status_code, 403)


class WhatsAppAbsentApiTests(ApiCase):
    def setUp(self):
        super().setUp()
        Student.objects.filter(pk=self.u['s1'].pk).update(phone='0942123456')
        self.day = timezone.localdate().isoformat()
        Attendance.objects.create(student=self.u['s1'], date=timezone.localdate(), status='absent')

    def test_preview_lists_absentees_and_sends_nothing(self):
        with mock.patch('halaqat.views._queue_whatsapp_absent_messages') as send:
            r = self.call('admin', 'POST', 'whatsapp/absent/preview/',
                          {'date': self.day, 'message': 'غاب {student_name} في {date}'})
            self.assertEqual(r.status_code, 200, r.content)
            send.assert_not_called()
        body = r.json()
        self.assertEqual([p['id'] for p in body['people']], [self.u['s1'].pk])
        self.assertTrue(body['people'][0]['can_send'])

    def test_bad_placeholder_and_roles(self):
        bad = self.call('admin', 'POST', 'whatsapp/absent/preview/', {'date': self.day, 'message': 'مرحبا {oops}'})
        self.assertEqual(bad.status_code, 400)
        for who in ('teacher', 'viewer'):
            self.assertEqual(self.call(who, 'POST', 'whatsapp/absent/preview/',
                                       {'date': self.day, 'message': 'x'}).status_code, 403)

    def test_confirm_starts_send_once_and_rejects_replay(self):
        token = self.call('admin', 'POST', 'whatsapp/absent/preview/',
                          {'date': self.day, 'message': 'غاب {student_name}'}).json()['token']
        payload = {'token': token, 'recipients': [self.u['s1'].pk]}
        with mock.patch('halaqat.views._queue_whatsapp_absent_messages') as send, \
                mock.patch('threading.Thread') as thread:
            r = self.call('admin', 'POST', 'whatsapp/absent/confirm/', payload)
            self.assertEqual(r.status_code, 200, r.content)
            thread.assert_called_once()
            views_lock = app_api.views._WHATSAPP_SEND_LOCK
            if views_lock.locked():
                views_lock.release()                      # الخيط الوهمي لا يحرّر القفل
            again = self.call('admin', 'POST', 'whatsapp/absent/confirm/', payload)
            self.assertEqual(again.status_code, 409)
            if views_lock.locked():
                views_lock.release()

    def test_confirm_rejects_unknown_recipient_and_other_user_token(self):
        token = self.call('admin', 'POST', 'whatsapp/absent/preview/',
                          {'date': self.day, 'message': 'x'}).json()['token']
        self.assertEqual(self.call('admin', 'POST', 'whatsapp/absent/confirm/',
                                   {'token': token, 'recipients': [999999]}).status_code, 400)
        self.assertEqual(self.call('dev', 'POST', 'whatsapp/absent/confirm/',
                                   {'token': token, 'recipients': [self.u['s1'].pk]}).status_code, 409)


class DataTransferApiTests(ApiCase):
    def upload(self, who, path, field, content, **extra):
        from django.core.files.uploadedfile import SimpleUploadedFile
        kw = {'HTTP_AUTHORIZATION': 'Bearer ' + self.token(who)}
        data = {field: SimpleUploadedFile('f.bin', content), **extra}
        return self.client.post(BASE + path, data, **kw)

    def test_only_developer_may_transfer_data(self):
        for path, field in (('developer/import/excel/', 'excel_file'), ('developer/sqlite/import/', 'sqlite_file')):
            self.assertEqual(self.upload('admin', path, field, b'x').status_code, 403, path)
        self.assertEqual(self.call('admin', 'GET', 'developer/sqlite/export/').status_code, 403)

    def test_missing_or_corrupt_files_are_400(self):
        r = self.client.post(BASE + 'developer/import/excel/', {}, HTTP_AUTHORIZATION='Bearer ' + self.token('dev'))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.upload('dev', 'developer/import/excel/', 'excel_file', b'not xlsx').status_code, 400)
        self.assertEqual(self.upload('dev', 'developer/sqlite/import/', 'sqlite_file', b'not sqlite').status_code, 400)

    def test_sqlite_export_returns_file(self):
        r = self.call('dev', 'GET', 'developer/sqlite/export/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment', r['Content-Disposition'])
        self.assertTrue(b''.join(r.streaming_content if r.streaming else [r.content]).startswith(b'SQLite format 3'))

    def test_phones_excel_import_requires_manage_and_file(self):
        self.assertEqual(self.upload('teacher', 'students/phones/import/', 'file', b'x').status_code, 403)
        r = self.client.post(BASE + 'students/phones/import/', {}, HTTP_AUTHORIZATION='Bearer ' + self.token('admin'))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.upload('admin', 'students/phones/import/', 'file', b'junk').status_code, 400)


class AssistantExtrasApiTests(ApiCase):
    """كتالوج الكيانات وقائمة الأسئلة الفاشلة للتطبيق."""

    def test_entities_catalog_is_for_assistant_users_only(self):
        r = self.call('admin', 'GET', 'assistant/entities/')
        self.assertEqual(r.status_code, 200)
        catalog = r.json()['catalog']
        keys = {e['key'] for e in catalog['entities']}
        self.assertTrue({'students', 'attendance', 'recitations', 'course_attendance'} <= keys)
        self.assertIn('this_month', {p['key'] for p in catalog['periods']})
        for who in ('teacher', 'viewer'):
            self.assertEqual(self.call(who, 'GET', 'assistant/entities/').status_code, 403, who)

    def test_failed_questions_listing(self):
        from .models import AssistantQuery
        AssistantQuery.objects.create(user='x', question='سؤال لم يُجَب', spec='', via='ai', rows=0, ok=False, error='خارج النطاق')
        r = self.call('admin', 'GET', 'assistant/failures/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual([row['question'] for row in r.json()['rows']], ['سؤال لم يُجَب'])
        self.assertEqual(self.call('teacher', 'GET', 'assistant/failures/').status_code, 403)
