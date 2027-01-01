import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import caches
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import cache_utils
from .models import (Attendance, Circle, Course, CourseTeacherAttendance, Sabr, Student,
                     Teacher, TeacherAccount, TeacherAttendance, TeacherDailyAttendance)
from .roles import TEACHER_GROUP


class AccessReviewTests(TestCase):
    def setUp(self):
        for name in ('default', 'memory'):
            caches[name].clear()
        warm = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        warm.start()
        self.addCleanup(warm.stop)
        User = get_user_model()
        self.admin = User.objects.create_superuser('security-admin', password='test')
        self.teacher_user = User.objects.create_user('security-teacher', password='test')
        self.t1 = Teacher.objects.create(name='المعلم المسموح')
        self.t2 = Teacher.objects.create(name='المعلم السري')
        self.c1 = Circle.objects.create(name='الحلقة المسموحة', teacher=self.t1)
        self.c2 = Circle.objects.create(name='الحلقة السرية', teacher=self.t2)
        self.account = TeacherAccount.objects.create(user=self.teacher_user, teacher=self.t1)
        self.s1 = Student.objects.create(name='الطالب المسموح', circle=self.c1)
        self.s2 = Student.objects.create(name='الطالب السري', circle=self.c2)
        self.day = timezone.localdate()
        self.own_date = self.day - datetime.timedelta(days=10)
        self.other_date = self.day - datetime.timedelta(days=100)
        for student, date in ((self.s1, self.own_date), (self.s2, self.other_date)):
            Attendance.objects.create(student=student, date=date, status='present')
            Sabr.objects.create(student=student, date=self.day)
        TeacherAttendance.objects.create(teacher=self.t1, circle=self.c1, date=self.own_date)
        TeacherAttendance.objects.create(teacher=self.t2, circle=self.c2, date=self.other_date)
        course = Course.objects.create(name='الدورة السرية')
        CourseTeacherAttendance.objects.create(course=course, teacher=self.t2, date=self.day)
        TeacherDailyAttendance.objects.create(teacher=self.t2, date=self.day)
        cache_utils.invalidate_reference()

    def test_administrative_pages_and_mutations_are_denied_server_side(self):
        self.client.force_login(self.teacher_user)
        pages = [('admin_panel', []), ('sort_students', []), ('sort_students_export', ['xlsx']),
                 ('teacher_links', []), ('circles_order', []), ('withdrawn_students', []),
                 ('edit_circle', [self.c2.pk]), ('edit_course', [1]), ('stats_assistant', []),
                 ('stats_assistant_failures', [])]
        for name, args in pages:
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 403)
        actions = [('admin_panel', []), ('delete_circle', [self.c2.pk]),
                   ('delete_student', [self.s2.pk]), ('delete_viewer', [self.admin.pk]),
                   ('delete_teacher', [self.t2.pk]),
                   ('sort_students_move', []), ('sort_students_add', []), ('sort_students_delete', []),
                   ('teacher_link_set', []), ('waiting_student_move', []),
                   ('stats_assistant_run', []), ('stats_assistant_ask', []),
                   ('stats_assistant_export', ['xlsx'])]
        for name, args in actions:
            with self.subTest(name=name):
                self.assertEqual(self.client.post(reverse(name, args=args), {}).status_code, 403)
        self.assertTrue(Circle.objects.filter(pk=self.c2.pk).exists())
        self.assertIsNone(Student.objects.get(pk=self.s2.pk).withdrawn_at)
        home = self.client.get(reverse('home'))
        self.assertNotContains(home, 'href="' + reverse('admin_panel') + '"')
        self.assertNotContains(home, 'href="' + reverse('withdrawn_students') + '"')

    def test_admin_and_viewer_behaviour_is_preserved(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('admin_panel')).status_code, 200)
        self.assertEqual(self.client.get(reverse('sort_students')).status_code, 200)
        self.assertEqual(self.client.get(reverse('stats_assistant')).status_code, 200)
        viewer = get_user_model().objects.create_user('viewer-review', password='test')
        viewer.groups.add(Group.objects.get_or_create(name='مشاهد')[0])
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(reverse('stats_page')).status_code, 200)
        self.assertNotEqual(self.client.get(reverse('admin_panel')).status_code, 200)

    def test_teacher_stats_and_pdf_exclude_other_circles_and_global_staff(self):
        self.client.force_login(self.teacher_user)
        for params in ({}, {'who': 'staff'}, {'scope': self.c2.pk}, {'scope': self.c1.pk}):
            with self.subTest(params=params):
                r = self.client.get(reverse('stats_page'), params)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.context['first_record'], self.own_date)
                self.assertNotContains(r, self.t2.name)
                self.assertNotContains(r, self.c2.name)
                self.assertNotContains(r, 'الدورة السرية')
                if r.context['sabr_stats']:
                    self.assertEqual(r.context['sabr_stats']['students'], 1)
                    self.assertEqual(r.context['sabr_stats']['count'], 1)
                self.assertNotContains(r, reverse('stats_assistant'))
        with mock.patch('halaqat.pdf_reports.build_stats_pdf', return_value=b'%PDF-mock') as build:
            response = self.client.get(reverse('export_stats_pdf'), {'who': 'both'})
        self.assertEqual(response.status_code, 200)
        ctx = build.call_args.args[0]
        self.assertTrue(ctx['limited_to_circles'])
        self.assertEqual(ctx['sabr_stats']['count'], 1)
        self.assertNotIn(self.t2.name, str(ctx['staff_stats']))
        self.assertNotIn(self.c2.name, str(ctx['students_stats']))
        response = self.client.get('/api/v1/teacher/stats/meta/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['first_record'], self.own_date.isoformat())
        real_pdf = self.client.get(reverse('export_stats_pdf'))
        self.assertEqual(real_pdf.status_code, 200)
        self.assertTrue(real_pdf.content.startswith(b'%PDF'))

        self.client.force_login(self.admin)
        r = self.client.get(reverse('stats_page'))
        self.assertEqual(r.context['first_record'], self.other_date)
        self.assertEqual(r.context['sabr_stats']['count'], 2)
        self.assertContains(r, self.t2.name)
        self.assertContains(r, 'الدورة السرية')

    def test_no_circles_never_falls_back_to_global_stats(self):
        self.t1.circles.update(teacher=None)
        cache_utils.invalidate_reference()
        self.client.force_login(self.teacher_user)
        r = self.client.get(reverse('stats_page'))
        self.assertEqual(r.context['first_record'], self.day)
        self.assertEqual(r.context['sabr_stats']['students'], 0)
        self.assertEqual(r.context['sabr_stats']['count'], 0)
        self.assertNotContains(r, self.t2.name)
        self.assertNotContains(r, self.c2.name)

    def test_unlink_does_not_promote_teacher_to_admin(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('teacher_accounts'), {'action': 'unlink', 'account_id': self.account.pk})
        self.assertFalse(TeacherAccount.objects.filter(pk=self.account.pk).exists())
        self.assertTrue(self.teacher_user.groups.filter(name=TEACHER_GROUP).exists())
        self.client.force_login(self.teacher_user)
        for name in ('home', 'admin_panel', 'stats_page'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_panel'), {}).status_code, 403)
        self.assertIn(self.client.get('/api/v1/teacher/circles/').status_code, (401, 403))
        self.assertEqual(self.client.post(reverse('logout')).status_code, 302)

    def test_link_marks_teacher_group_for_future_unlink(self):
        user = get_user_model().objects.create_user('linked-later', password='test')
        teacher = Teacher.objects.create(name='أستاذ جديد')
        self.client.force_login(self.admin)
        self.client.post(reverse('teacher_accounts'), {'action': 'link', 'teacher_id': teacher.pk, 'user_id': user.pk})
        self.assertTrue(user.groups.filter(name=TEACHER_GROUP).exists())
        self.assertTrue(TeacherAccount.objects.filter(user=user, teacher=teacher).exists())

    def test_teacher_can_edit_own_student_but_not_move_them(self):
        self.client.force_login(self.teacher_user)
        url = reverse('edit_student', args=[self.s1.pk])
        self.assertContains(self.client.get(url), 'نقل الطالب بين الحلقات متاح للإدارة فقط')
        response = self.client.post(url, {'name': self.s1.name, 'circle': self.c2.pk})
        self.assertRedirects(response, reverse('student_profile', args=[self.s1.pk]), fetch_redirect_response=False)
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.circle_id, self.c1.pk)
        self.assertEqual(self.client.get(reverse('edit_student', args=[self.s2.pk])).status_code, 403)
