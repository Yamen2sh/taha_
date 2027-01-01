"""اليومية: قرابات الأرقام، النقرات والردّات، السرد للمراجعة، البديل المؤقت، التقرير اليومي."""
import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import cache_utils, daily_report
from .models import (Attendance, Circle, Recitation, Sabr, Student, StudentExtraPhone, Teacher,
                     TeacherAccount)


class DailyFeatureTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.main = Teacher.objects.create(name='الأستاذ الأول')
        self.sub = Teacher.objects.create(name='الأستاذ البديل')
        self.circle = Circle.objects.create(name='حلقة أ', teacher=self.main,
                                            substitute_teacher=self.sub, substitute_date=self.today)
        self.own = Circle.objects.create(name='حلقة ب', teacher=self.sub)
        self.student = Student.objects.create(name='أحمد', circle=self.circle)
        self.mate = Student.objects.create(name='خالد', circle=self.circle)
        self.admin = User.objects.create_user('boss', password='x-pass-12345')
        self.teacher_user = User.objects.create_user('sub', password='x-pass-12345')
        TeacherAccount.objects.create(user=self.teacher_user, teacher=self.sub)
        cache_utils.invalidate_reference()
        self.client.force_login(self.admin)

    def recite(self, **extra):
        data = {'date': self.today.isoformat(), 'mode': 'pages', 'from_page': '1', 'to_page': '2', 'kind': 'new'}
        data.update(extra)
        return self.client.post(reverse('recitation_add', args=[self.student.pk]), data)

    def test_counts_are_saved(self):
        self.assertEqual(self.recite(naqarat='3', raddat='1').status_code, 200)
        record = Recitation.objects.get()
        self.assertEqual((record.naqarat, record.raddat), (3, 1))

    def test_negative_count_is_rejected(self):
        self.assertEqual(self.recite(naqarat='-1').status_code, 400)

    def test_partner_only_with_review(self):
        self.assertEqual(self.recite(partner_id=str(self.mate.pk)).status_code, 400)
        self.assertFalse(Recitation.objects.exists())
        self.assertEqual(self.recite(kind='review', partner_id=str(self.mate.pk)).status_code, 200)
        self.assertEqual(Recitation.objects.count(), 2)

    def test_substitute_keeps_teacher_and_sees_both_circles(self):
        self.assertEqual(self.circle.teacher_on(self.today), self.main)
        self.client.force_login(self.teacher_user)
        response = self.client.get(reverse('recitation_page'))
        self.assertEqual([c['id'] for c in response.context['circles']], [self.own.pk, self.circle.pk])
        self.assertContains(response, 'ملفي')
        self.assertContains(response, 'حلقاتي')

    def test_phone_add_and_delete_without_leaving_page(self):
        url = reverse('student_phones_json', args=[self.student.pk])
        bad = self.client.post(url, {'step': 'preview', 'action': 'add', 'number': '0944555666', 'label': 'جار'})
        self.assertEqual(bad.status_code, 400)
        token = self.client.post(url, {'step': 'preview', 'action': 'add', 'number': '0944555666',
                                       'label': 'خال'}).json()['token']
        done = self.client.post(url, {'step': 'confirm', 'token': token}).json()
        self.assertEqual(done['phones'][-1]['label'], 'خال')
        key = done['phones'][-1]['key']
        token = self.client.post(url, {'step': 'preview', 'action': 'delete', 'key': key}).json()['token']
        self.client.post(url, {'step': 'confirm', 'token': token})
        self.assertFalse(StudentExtraPhone.objects.exists())

    def test_daily_report_data_and_image(self):
        Attendance.objects.create(student=self.student, date=self.today, status='late')
        Sabr.objects.create(student=self.student, date=self.today, notes='الجزء الأول')
        self.recite(naqarat='2')
        report = daily_report.data(self.student, self.today)
        self.assertEqual(report['attendance']['status'], 'late')
        self.assertEqual(report['totals']['naqarat'], 2)
        self.assertEqual(len(report['sabr']), 1)
        response = self.client.get(reverse('student_daily_report', args=[self.student.pk]))
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))

    def test_api_update_status_from_absentees(self):
        Attendance.objects.create(student=self.student, date=self.today, status='absent')
        token = self.client.post('/api/app/v1/auth/login/',
                                 json.dumps({'username': 'boss', 'password': 'x-pass-12345'}),
                                 content_type='application/json').json()['token']
        response = self.client.post('/api/app/v1/absentees/update/', json.dumps({
            'student_id': self.student.pk, 'date': self.today.isoformat(), 'status': 'present'}),
            content_type='application/json', HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Attendance.objects.get().status, 'present')
