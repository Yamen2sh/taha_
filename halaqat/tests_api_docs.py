import json
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.cache import caches
from django.test import Client, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from . import app_api, cache_utils
from .models import Circle, Student, Teacher, TeacherAccount


class APIDocumentationTests(TestCase):
    def setUp(self):
        for name in ('default', 'memory'):
            caches[name].clear()
        patcher = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = get_user_model().objects.create_user('docs-teacher', password='secret')
        teacher = Teacher.objects.create(name='أستاذ الوثائق')
        circle = Circle.objects.create(name='حلقة الوثائق', teacher=teacher)
        TeacherAccount.objects.create(user=self.user, teacher=teacher)
        self.student = Student.objects.create(name='طالب الوثائق', circle=circle)
        cache_utils.invalidate_reference()

    def test_docs_and_schema_require_a_logged_in_session(self):
        for name in ('swagger_ui', 'openapi_schema'):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertIn('next=', response['Location'])
        # التوثيق للإدارة فقط: حساب الأستاذ يُمنع منه
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('swagger_ui')).status_code, 403)
        self.client.force_login(get_user_model().objects.get_or_create(
            username='docs-admin', defaults={'is_superuser': True, 'is_staff': True})[0])
        response = self.client.get(reverse('swagger_ui'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('openapi_schema'))
        self.assertContains(response, 'swagger-ui-bundle.js')
        self.assertContains(response, 'قاعدة البيانات الفعلية')
        self.assertNotContains(response, 'unpkg.com')
        self.assertIn('csrftoken', response.cookies)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIsNotNone(finders.find('drf_spectacular_sidecar/swagger-ui-dist/swagger-ui-bundle.js'))
        self.assertIsNotNone(finders.find('drf_spectacular_sidecar/swagger-ui-dist/swagger-ui.css'))
        self.assertIsNotNone(finders.find('halaqat/js/api_docs.js'))

    def test_schema_matches_registered_paths_and_distinct_auth(self):
        # التوثيق للإدارة فقط: حساب الأستاذ يُمنع منه
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('swagger_ui')).status_code, 403)
        self.client.force_login(get_user_model().objects.get_or_create(
            username='docs-admin', defaults={'is_superuser': True, 'is_staff': True})[0])
        response = self.client.get(reverse('openapi_schema'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        data = response.json()
        self.assertEqual(data['openapi'], '3.0.3')
        self.assertEqual(data['servers'][0]['url'], '/')
        self.assertEqual(len(data['paths']), 14 + len(app_api.openapi_paths()))
        for path, methods in data['paths'].items():
            with self.subTest(path=path):
                self.assertIsNotNone(resolve(re.sub(r'\{\w+\}', '1', path)))
                for method, op in methods.items():
                    self.assertIn(method, ('get', 'post'))
                    self.assertIn('200', op['responses'])
                    expected = [] if path.endswith(('/login/', '/ping/')) else (
                        [{'sessionAuth': []}] if path.startswith('/api/v1/') else [{'bearerAuth': []}])
                    self.assertEqual(op['security'], expected)
        self.assertEqual(set(data['paths']['/api/teacher-app/ping/']['get']['responses']), {'200'})
        self.assertIn('from', [p['name'] for p in data['paths']['/api/teacher-app/circle/stats/']['get']['parameters'] if p['required']])
        self.assertIn('to', [p['name'] for p in data['paths']['/api/teacher-app/circle/stats/']['get']['parameters'] if p['required']])

    def test_documented_login_and_bearer_requests_work(self):
        login = self.client.post('/api/teacher-app/login/',
            data=json.dumps({'username': 'docs-teacher', 'password': 'secret'}), content_type='application/json')
        self.assertEqual(login.status_code, 200)
        token = login.json()['token']
        response = self.client.get('/api/teacher-app/circle/students/', HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['students'][0]['id'], self.student.pk)
        response = self.client.get('/api/teacher-app/circle/stats/', {'from': timezone.localdate().isoformat(),
                                                                     'to': timezone.localdate().isoformat()},
                                   HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(response.status_code, 200)

    def test_session_write_csrf_works_without_bearer(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.get(reverse('recitation_page'))
        csrf = response.cookies['csrftoken'].value
        url = reverse('teacher_api:circle_attendance', args=[self.student.circle_id])
        payload = json.dumps({'date': timezone.localdate().isoformat(), 'status': 'present',
                              'student_id': self.student.pk})
        self.assertEqual(client.post(url, payload, content_type='application/json').status_code, 403)
        response = client.post(url, payload, content_type='application/json', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.student.pk, response.json()['saved'])
