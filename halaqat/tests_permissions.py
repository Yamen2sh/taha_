"""الأدوار الأربعة (+المشاهد): ما يستطيعه كل دور في الموقع، وصلاحية «أستاذ يضيف السبر»."""
import datetime

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.utils import timezone

from . import permissions as P
from . import roles
from .models import Circle, Sabr, Student, Teacher, TeacherAccount


def make_users():
    admin_dev = User.objects.create_superuser('dev', 'd@d.d', 'pw')
    admin = User.objects.create_user('adm', password='pw')                     # إداري دون مطوّر
    t1, t2 = Teacher.objects.create(name='أستاذ ١'), Teacher.objects.create(name='أستاذ ٢')
    c1, c2 = Circle.objects.create(name='ح١', teacher=t1), Circle.objects.create(name='ح٢', teacher=t2)
    group = Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0]
    teacher = User.objects.create_user('tch', password='pw'); teacher.groups.add(group)
    TeacherAccount.objects.create(user=teacher, teacher=t1)
    teacher_sabr = User.objects.create_user('tsb', password='pw'); teacher_sabr.groups.add(group)
    TeacherAccount.objects.create(user=teacher_sabr, teacher=t2, can_add_sabr=True)
    viewer = User.objects.create_user('vw', password='pw')
    viewer.groups.add(Group.objects.get_or_create(name=roles.VIEWER_GROUP)[0])
    s1 = Student.objects.create(name='طالب١', circle=c1)
    s2 = Student.objects.create(name='طالب٢', circle=c2)
    return dict(dev=admin_dev, admin=admin, teacher=teacher, teacher_sabr=teacher_sabr, viewer=viewer,
                c1=c1, c2=c2, s1=s1, s2=s2)


class RoleMatrixTests(TestCase):
    def setUp(self):
        self.u = make_users()

    def test_roles_are_detected(self):
        u = self.u
        self.assertEqual(P.role_of(u['dev']), P.ROLE_DEVELOPER)
        self.assertEqual(P.role_of(u['admin']), P.ROLE_ADMIN)
        self.assertEqual(P.role_of(u['teacher']), P.ROLE_TEACHER)
        self.assertEqual(P.role_of(u['teacher_sabr']), P.ROLE_TEACHER_SABR)
        self.assertEqual(P.role_of(u['viewer']), P.ROLE_VIEWER)

    def test_unlinked_or_inactive_accounts_have_no_role(self):
        ghost = User.objects.create_user('ghost', password='pw')
        ghost.groups.add(Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0])      # أستاذ بلا ربط
        self.assertIsNone(P.role_of(ghost))
        self.u['admin'].is_active = False
        self.assertIsNone(P.role_of(self.u['admin']))
        self.assertFalse(P.capabilities(ghost))

    def test_capability_matrix(self):
        u = self.u
        can = lambda who, cap: P.has_cap(u[who], cap)
        for cap in P.CAPABILITIES:                                   # المطوّر: كل شيء
            self.assertTrue(can('dev', cap), cap)
        for cap in ('developer.tools', 'accounts.manage', 'backup.send'):   # الإداري: لا مطوّر ولا حسابات
            self.assertFalse(can('admin', cap), cap)
        for cap in ('students.manage', 'circles.manage', 'assistant.use', 'sabr.delete', 'phones.manage'):
            self.assertTrue(can('admin', cap), cap)
        for who in ('teacher', 'teacher_sabr', 'viewer'):            # لا إدارة لغير الإداريين
            for cap in ('students.manage', 'circles.manage', 'teachers.manage', 'assistant.use',
                        'developer.tools', 'accounts.manage', 'sabr.delete'):
                self.assertFalse(can(who, cap), (who, cap))
        # السبر: الأستاذ يطّلع فقط، وصاحب الصلاحية يضيف ويعدّل دون حذف
        self.assertEqual([can('teacher', c) for c in ('sabr.read', 'sabr.add', 'sabr.update')], [True, False, False])
        self.assertEqual([can('teacher_sabr', c) for c in ('sabr.read', 'sabr.add', 'sabr.update', 'sabr.delete')],
                         [True, True, True, False])
        self.assertTrue(can('teacher', 'attendance.write') and can('teacher', 'recitation.write'))
        self.assertFalse(can('viewer', 'attendance.write') or can('viewer', 'recitation.write'))

    def test_every_role_cap_is_a_documented_capability(self):
        for role, caps in P._ROLE_CAPS.items():
            self.assertLessEqual(set(caps), set(P.CAPABILITIES), role)


class TeacherSabrWebTests(TestCase):
    def setUp(self):
        self.u = make_users()
        self.add = lambda who, sid, **kw: (self.client.force_login(self.u[who]) or
                                           self.client.post(f'/sabr/student/{sid}/add/', kw))

    def test_plain_teacher_cannot_add(self):
        r = self.add('teacher', self.u['s1'].id, notes='x')
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Sabr.objects.exists())

    def test_teacher_with_flag_adds_for_own_students_only(self):
        ok = self.add('teacher_sabr', self.u['s2'].id, notes='ممتاز')          # طالب حلقته (ح٢)
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(Sabr.objects.get().notes, 'ممتاز')
        other = self.add('teacher_sabr', self.u['s1'].id, notes='ليس لي')       # طالب حلقة أخرى
        self.assertEqual(other.status_code, 403)
        self.assertEqual(Sabr.objects.count(), 1)

    def test_teacher_with_flag_updates_but_cannot_delete(self):
        self.add('teacher_sabr', self.u['s2'].id, notes='a')
        sid = Sabr.objects.get().id
        up = self.client.post(f'/sabr/{sid}/update/', {'notes': 'b'})
        self.assertEqual(up.status_code, 200)
        self.assertEqual(Sabr.objects.get().notes, 'b')
        self.assertEqual(self.client.post(f'/sabr/{sid}/delete/').status_code, 403)
        self.assertEqual(Sabr.objects.count(), 1)

    def test_sabr_page_flags_follow_role(self):
        flags = {}
        for who in ('teacher', 'teacher_sabr', 'admin', 'viewer'):
            self.client.force_login(self.u[who])
            ctx = self.client.get('/sabr/').context
            flags[who] = (ctx['read_only'], ctx['can_delete'])
        self.assertEqual(flags, {'teacher': (True, False), 'teacher_sabr': (False, False),
                                 'admin': (False, True), 'viewer': (False, False)})

    def test_admin_toggle_from_accounts_page(self):
        self.client.force_login(self.u['dev'])
        acc = TeacherAccount.objects.get(user=self.u['teacher'])
        self.client.post('/admin-panel/teacher-accounts/', {'action': 'toggle_sabr', 'account_id': acc.id})
        acc.refresh_from_db()
        self.assertTrue(acc.can_add_sabr)
        self.client.post('/admin-panel/teacher-accounts/', {'action': 'toggle_sabr', 'account_id': acc.id})
        acc.refresh_from_db()
        self.assertFalse(acc.can_add_sabr)

    def test_non_developer_admin_cannot_manage_accounts(self):
        self.client.force_login(self.u['admin'])
        acc = TeacherAccount.objects.get(user=self.u['teacher'])
        r = self.client.post('/admin-panel/teacher-accounts/', {'action': 'toggle_sabr', 'account_id': acc.id})
        self.assertEqual(r.status_code, 403)
        acc.refresh_from_db()
        self.assertFalse(acc.can_add_sabr)
