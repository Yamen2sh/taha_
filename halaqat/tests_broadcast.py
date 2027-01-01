from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Circle, Student


class GroupMessageTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('boss', password='x'))
        self.circle = Circle.objects.create(name='حلقة')
        self.student = Student.objects.create(name='أحمد', circle=self.circle, phone='0933123456')

    @mock.patch('halaqat.broadcast.threading')
    def test_preview_then_confirm(self, threading_mock):
        thread = threading_mock.Thread
        response = self.client.post(reverse('whatsapp_group_preview'),
                                    {'group': 'circles', 'circles': [self.circle.pk], 'message': 'مرحبا {student_name}'})
        self.assertContains(response, 'أحمد')
        thread.assert_not_called()
        data = {'preview_token': response.context['token'], 'recipients': [self.student.pk]}
        self.client.post(reverse('whatsapp_group_confirm'), data)
        thread.assert_called_once()
        from .broadcast import _WHATSAPP_SEND_LOCK
        _WHATSAPP_SEND_LOCK.release()

    def test_all_students_sorted_by_name(self):
        other = Circle.objects.create(name='أ')
        for name in ('يوسف', 'إبراهيم', 'بلال'):
            Student.objects.create(name=name, circle=other)
        response = self.client.post(reverse('whatsapp_group_preview'), {'group': 'all', 'message': 'مرحبا'})
        self.assertEqual([p['name'] for p in response.context['people']],
                         ['إبراهيم', 'أحمد', 'بلال', 'يوسف'])
