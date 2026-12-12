"""اختبار عرض صفوف الهواتف داخل سياق الطلب في صفحات الموقع الثلاث."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Circle, Student


class PhonePagesTests(TestCase):
    def setUp(self):
        caches['default'].clear()
        caches['memory'].clear()
        self.warmup = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        self.warmup.start()
        self.addCleanup(self.warmup.stop)
        self.admin = get_user_model().objects.create_superuser('admin', password='test-password')
        self.client.force_login(self.admin)
        circle = Circle.objects.create(name='حلقة الاختبار')
        self.student = Student.objects.create(
            name='طالب الاختبار', circle=circle,
            phone='0942123456', phone_label='الأب',
            phone_alt1='0966666666', phone_alt1_label='الطالب',
            notes='ملاحظة اختبار',
        )
        self.waiting = Student.objects.create(
            name='طالب منتظر', waiting_since=timezone.now(),
            phone='0942111222', phone_label='الأم',
        )

    def test_student_profile_renders_contact_rows(self):
        response = self.client.get(reverse('student_profile', args=[self.student.pk]))
        self.assertContains(response, 'الأب')
        self.assertContains(response, 'الطالب')
        self.assertContains(response, 'https://wa.me/963942123456')
        self.assertContains(response, 'tel:+963966666666')
        self.assertContains(response, 'ملاحظة اختبار')

    def test_phone_list_renders_contact_rows(self):
        response = self.client.get(reverse('phones_page'))
        self.assertContains(response, 'طالب الاختبار')
        self.assertContains(response, 'الأب')
        self.assertContains(response, 'https://wa.me/963942123456')
        self.assertContains(response, 'tel:+963966666666')

    def test_waiting_list_renders_contact_rows(self):
        response = self.client.get(reverse('withdrawn_students'))
        self.assertContains(response, 'طالب منتظر')
        self.assertContains(response, 'الأم')
        self.assertContains(response, 'https://wa.me/963942111222')
        self.assertContains(response, 'tel:+963942111222')

    def test_profile_without_phone_still_renders(self):
        student = Student.objects.create(name='طالب بلا رقم')
        response = self.client.get(reverse('student_profile', args=[student.pk]))
        self.assertContains(response, 'طالب بلا رقم')
        self.assertNotContains(response, 'https://wa.me/')
