import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import cache_utils
from .models import Attendance, Circle, Recitation, Student, Teacher, TeacherAccount, TeacherAttendance


class DashboardTests(TestCase):
    def setUp(self):
        caches['default'].clear()
        caches['memory'].clear()
        patcher = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.today = timezone.localdate()
        self.admin = get_user_model().objects.create_superuser('dashboard_admin', password='password')
        self.user = get_user_model().objects.create_user('dashboard_teacher', password='password')
        self.t1 = Teacher.objects.create(name='الأستاذ الأول')
        self.t2 = Teacher.objects.create(name='الأستاذ الآخر')
        self.c1 = Circle.objects.create(name='الحلقة الأولى', teacher=self.t1)
        self.c2 = Circle.objects.create(name='الحلقة الأخرى', teacher=self.t2)
        TeacherAccount.objects.create(user=self.user, teacher=self.t1)
        self.s1 = Student.objects.create(name='طالب الأول', circle=self.c1)
        self.s2 = Student.objects.create(name='طالب لم تسجل حالته', circle=self.c1)
        self.other = Student.objects.create(name='طالب الحلقة الأخرى', circle=self.c2)
        self.waiting = Student.objects.create(name='قائمة الانتظار', waiting_since=timezone.now())
        self.parked = Student.objects.create(name='طالب بالحاوية', circle=self.c1, parked_at=timezone.now())
        self.withdrawn = Student.objects.create(name='طالب مفصول', circle=self.c1, withdrawn_at=timezone.now())
        self.flagged_waiting = Student.objects.create(name='طالب مؤقت', circle=self.c1, waiting_since=timezone.now())
        for day in (self.today, self.today - datetime.timedelta(days=1), self.today - datetime.timedelta(days=2)):
            Attendance.objects.create(student=self.s1, date=day, status='absent')
            Attendance.objects.create(student=self.other, date=day, status='absent')
        for student in (self.parked, self.withdrawn, self.flagged_waiting):
            Attendance.objects.create(student=student, date=self.today, status='present')
        Recitation.objects.create(student=self.s1, date=self.today, from_page=1, to_page=2)
        Recitation.objects.create(student=self.other, date=self.today, from_page=1, to_page=4)
        Recitation.objects.create(student=self.s1, date=self.today, kind='reading', from_page=1, to_page=3)
        Recitation.objects.create(student=self.s1, date=self.today, partner_role='listener', from_page=1, to_page=2)
        cache_utils.invalidate_reference()

    def test_teacher_dashboard_is_scoped_and_never_calls_unrecorded_absent(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_students'], 2)
        self.assertEqual(response.context['total_recorded'], 1)
        self.assertEqual(response.context['counts'], {'present': 0, 'late': 0, 'excused': 0, 'absent': 1, 'unrecorded': 1})
        self.assertEqual(response.context['recitation'], {'students': 1, 'count': 1, 'pages': 2})
        self.assertEqual(response.context['repeated_count'], 1)
        self.assertEqual(response.context['new_count'], 2)
        self.assertIsNone(response.context['waiting_count'])
        self.assertContains(response, 'الحلقة الأولى')
        for name in ('الحلقة الأخرى', 'طالب الحلقة الأخرى', 'طالب بالحاوية', 'طالب مفصول', 'طالب مؤقت'):
            self.assertNotContains(response, name)
        self.assertContains(response, 'ليسوا غائبين تلقائيًا')

    def test_admin_counts_all_allowed_students_and_waiting_separately(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['total_students'], 3)
        self.assertEqual(response.context['total_recorded'], 2)
        self.assertEqual(response.context['counts']['absent'], 2)
        self.assertEqual(response.context['counts']['unrecorded'], 1)
        self.assertEqual(response.context['recitation'], {'students': 2, 'count': 2, 'pages': 6})
        self.assertEqual(response.context['waiting_count'], 1)
        self.assertEqual(response.context['repeated_count'], 2)
        self.assertContains(response, 'الحلقة الأخرى')

    def test_absence_threshold_and_selected_date_are_bounded(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('home'), {'absence_days': '7', 'absence_min': '4'})
        self.assertEqual(response.context['repeated_count'], 0)
        self.assertEqual((response.context['absence_days'], response.context['absence_min']), (7, 4))
        response = self.client.get(reverse('home'), {'absence_days': '999999', 'absence_min': '-2',
                                                     'date': (self.today + datetime.timedelta(days=1)).isoformat()})
        self.assertEqual((response.context['absence_days'], response.context['absence_min']), (30, 3))
        self.assertEqual(response.context['selected_date'], self.today)
        yesterday = self.today - datetime.timedelta(days=1)
        response = self.client.get(reverse('home'), {'date': yesterday.isoformat()})
        self.assertEqual(response.context['counts']['absent'], 1)
        self.assertEqual(response.context['recitation']['students'], 0)
        self.assertEqual(response.context['new_count'], 0)  # طلاب أُضيفوا بعد التاريخ

    def test_empty_circle_and_no_recordings_are_not_described_as_absence(self):
        self.client.force_login(self.admin)
        self.s1.delete(); self.s2.delete(); self.other.delete()
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['total_students'], 0)
        self.assertEqual(response.context['counts']['absent'], 0)
        self.assertEqual(response.context['eligible_circles'], 0)
        self.assertEqual(response.context['incomplete_circles'], [])
        self.assertContains(response, 'بلا طلاب')

    def test_teacher_attendance_affects_circle_completion_and_substitute_day(self):
        self.client.force_login(self.user)
        Attendance.objects.create(student=self.s2, date=self.today, status='present')
        response = self.client.get(reverse('home'))
        self.assertTrue(response.context['circle_rows'][0]['teacher_missing'])
        TeacherAttendance.objects.create(teacher=self.t1, circle=self.c1, date=self.today, status='present')
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['circle_rows'][0]['state'], 'ok')
        self.c1.substitute_teacher = self.t2
        self.c1.substitute_date = self.today
        self.c1.save()
        cache_utils.invalidate_reference()
        response = self.client.get(reverse('home'))
        self.assertTrue(response.context['circle_rows'][0]['teacher_missing'])
        TeacherAttendance.objects.create(teacher=self.t2, circle=self.c1, date=self.today, status='present')
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['circle_rows'][0]['state'], 'ok')

    def test_absences_and_linked_csv_respect_teacher_scope(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('absentees_list'))
        self.assertContains(response, self.s1.name)
        self.assertNotContains(response, self.other.name)
        self.assertNotContains(response, self.c2.name)
        response = self.client.get(reverse('absentees_list'), {'circle': self.c2.pk})
        self.assertNotContains(response, self.other.name)
        response = self.client.get(reverse('export_attendance_csv'))
        self.assertContains(response, self.s1.name)
        self.assertNotContains(response, self.other.name)
        response = self.client.get(reverse('export_attendance_csv'), {'circle': self.c2.pk})
        self.assertNotContains(response, self.other.name)

    def test_extreme_date_does_not_cause_underflow(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('home'), {'date': '0001-01-01', 'absence_days': '365'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['selected_date'], datetime.date(1, 1, 1))

    def test_view_all_lists_remains_scoped(self):
        for i in range(6):
            s = Student.objects.create(name=f'إضافي {i}', circle=self.c1)
            for offset in range(3):
                Attendance.objects.create(student=s, date=self.today - datetime.timedelta(days=offset), status='absent')
        self.client.force_login(self.user)
        response = self.client.get(reverse('home'))
        self.assertEqual(response.context['repeated_count'], 7)
        self.assertEqual(len(response.context['repeated_absences']), 5)
        self.assertContains(response, 'عرض الجميع')
        response = self.client.get(reverse('home'), {'show_absences':'1', 'show_new':'1'})
        self.assertEqual(len(response.context['repeated_absences']), 7)
        self.assertEqual(len(response.context['new_students']), 8)
        self.assertNotContains(response, self.other.name)

    def test_shortcuts_and_historical_explanation(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('home'))
        self.assertNotContains(response, '#add-student')
        self.assertContains(response, reverse('stats_page') + '?who=students')
        self.assertContains(response, 'حالة الطالب وحلقته الحالية')
        self.client.force_login(self.admin)
        response = self.client.get(reverse('home'))
        self.assertContains(response, reverse('admin_panel') + '#add-student')
        self.assertContains(response, 'قائمة الانتظار تعبّر عن وضعها الحالي')
