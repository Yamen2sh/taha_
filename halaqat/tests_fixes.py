"""
اختبارات الإصلاحات الأخيرة (شغّلها بـ: python manage.py test halaqat):
  • صفحات المطور والنسخ الاحتياطي والترحيل للمدير العام فقط، والإرسال إلى تلغرام بطلب POST.
  • المساعد الإحصائي لا يسقط مع أرقام ضخمة، وإعادة محاولة Gemini لا تُرسل حقل model.
  • نموذج «واتساب الغائبين» يحسب تاريخه الافتراضي عند كل عرض لا عند إقلاع الخادم.
  • كلمة مرور حساب المشاهد تمرّ على AUTH_PASSWORD_VALIDATORS.
  • استيراد Excel يقتطع الحقول الطويلة بما يوافق حدود PostgreSQL.
  • اختيار مفتاح الذكاء الاصطناعي لا يُرسل مفتاح مزوّد إلى مزوّد آخر.
  • مُدخلات الطلبات المشوّهة (معرّفات/حلقة/أعمار) ترجع 400 أو تُتجاهل بدل خطأ 500.
  • رسائل واتساب للغائبين: التحقق من النص، الهاتف «-» ناقص لا فاشل، قفل ضد التكرار، الخيط لا يموت بصمت.
  • بطاقات الحلقات تحسب الأستاذ البديل يوم الربط المؤقت، وتصدير CSV يتجاهل الموضوعين في الحاوية.
  • Gemini: النماذج القديمة تُستبدل تلقائياً عند 404، إعادة المحاولة للأعطال العابرة، ومستوى التفكير.
  • استيراد SQLite: يفهم صيغ التواريخ المختلفة، يحفظ أختام الوقت الأصلية، ويرفض القيم الإلزامية الفارغة برسالة واضحة.
  • الإحصاءات تحسب المسنَدين لحلقات فقط (لا مفصول/منتظر/موقوف) وتتبع حلقة الطالب الحالية بعد النقل.
  • سجل الحضور والتسميع بلا حقل حلقة: الأرقام تتبع الطالب أينما انتقل، ومؤشر الاكتمال
    وأيام الدوام يُشتقّان من طلاب الحلقة الحاليين.
  • الأرقام الاحتياطية: يُجرَّب الرقم التالي عند تعذّر الإرسال أو إن لم يكن على واتساب.
  • تصدير جهات الاتصال/Excel واستيراد الأرقام (الفارغ لا يمسح).
  • نطاق حساب الأستاذ: حلقاته فقط؛ المدير يرى الكل.
  • «الدورات القرآنية»: تاغات حلقات صغيرة بدل البطاقات الكبيرة.
  • المفصولون وقائمة الانتظار والموقوفون خارج كل إحصاء وعدد وقائمة (الحلقات، الدورات،
    صفحاتهما، CSV، السبر، الرئيسية، الدورات القرآنية، ومساعد الإحصاء).
"""
import datetime
import json
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from halaqat import ai_query, cache_utils, sqlite_transfer, views
from halaqat.forms import ViewerAccountForm, WhatsAppAbsentForm
from halaqat.models import (Attendance, Circle, Course, Recitation, Student, Teacher,
                            TeacherAttendance)


class _NoWarmup:
    """يمنع خيط التحميل المسبق للكاش أثناء الاختبارات (كما في tests_security)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._orig_warm = cache_utils.warm_cache_async
        cache_utils.warm_cache_async = lambda *a, **k: False

    @classmethod
    def tearDownClass(cls):
        cache_utils.warm_cache_async = cls._orig_warm
        super().tearDownClass()


class SuperuserOnlyTests(_NoWarmup, TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser('boss', password='Str0ng-pass-12345')
        # حساب عادي: ليس «مشاهداً» وليس مديراً عاماً
        self.staff = User.objects.create_user('supervisor', password='Str0ng-pass-12345')

    def test_non_superuser_is_bounced_from_developer_page(self):
        self.client.force_login(self.staff)
        resp = self.client.get(reverse('developer_page'))
        self.assertRedirects(resp, reverse('home'), fetch_redirect_response=False)

    def test_non_superuser_gets_403_json_on_dangerous_posts(self):
        self.client.force_login(self.staff)
        for name in ('developer_run_migrations', 'developer_sqlite_import', 'developer_fill_defaults',
                     'developer_cache_refresh', 'send_all_data_telegram', 'migrate_sqlite_to_postgres'):
            resp = self.client.post(reverse(name))
            self.assertEqual(resp.status_code, 403, name)
            self.assertFalse(resp.json()['ok'], name)

    def test_non_superuser_cannot_download_the_backup(self):
        self.client.force_login(self.staff)
        resp = self.client.get(reverse('send_all_data_telegram') + '?download=1')
        self.assertRedirects(resp, reverse('home'), fetch_redirect_response=False)

    def test_telegram_send_requires_post_even_for_superuser(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('send_all_data_telegram'))
        self.assertEqual(resp.status_code, 405)
        self.assertFalse(resp.json()['ok'])

    def test_developer_link_is_shown_only_to_superuser(self):
        dev_url = reverse('developer_page')
        self.client.force_login(self.staff)
        resp = self.client.get(reverse('help_page'))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, dev_url)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('help_page')), dev_url)


class AssistantSpecRobustnessTests(SimpleTestCase):
    TODAY = datetime.date(2026, 11, 25)

    def test_huge_numbers_do_not_crash_validation(self):
        spec, _w = ai_query.validate_spec({'age_min': '1e999'}, [], self.TODAY)
        self.assertIsNone(spec['age_min'])
        spec, _w = ai_query.validate_spec({'age_max': 10 ** 400}, [], self.TODAY)
        self.assertIsNone(spec['age_max'])
        spec, _w = ai_query.validate_spec({'limit': float('inf')}, [], self.TODAY)
        self.assertEqual(spec['limit'], ai_query.DEFAULT_LIMIT)
        spec, _w = ai_query.validate_spec(
            {'conditions': [{'metric': 'absent', 'op': '>', 'value': 10 ** 400}]}, [], self.TODAY)
        self.assertEqual(spec['conditions'], [])


class _FakeResponse:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


class _FakeHttp:
    def __init__(self, *responses, models=()):
        self.responses = list(responses)
        self.calls = []
        self.models = list(models)

    def post(self, url, timeout=None, headers=None, json=None):
        self.calls.append({'url': url, 'json': json})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, url, headers=None, timeout=None):
        return _FakeResponse(200, {'models': [
            {'name': 'models/' + name, 'supportedGenerationMethods': ['generateContent']} for name in self.models]})


class GeminiRetryTests(SimpleTestCase):
    def setUp(self):
        ai_query._MODEL_OVERRIDE.clear()
        self.addCleanup(ai_query._MODEL_OVERRIDE.clear)

    def test_retry_after_404_sends_no_model_field(self):
        args = {'subject': 'students', 'group_by': 'person'}
        ok = _FakeResponse(200, {'candidates': [{'content': {'parts': [
            {'functionCall': {'name': ai_query.TOOL_NAME, 'args': args}}]}}]})
        http = _FakeHttp(_FakeResponse(404), ok)
        spec = ai_query.ask_llm('كم غاب الطلاب؟', datetime.date(2026, 11, 25), ['حلقة'], 'KEY', 'gemini-bogus',
                                http=http, base_url='https://generativelanguage.googleapis.com/v1beta')
        self.assertEqual(spec, args)
        self.assertEqual(len(http.calls), 2)
        self.assertNotIn('model', http.calls[1]['json'])          # جسم Gemini لا يحوي model (المسار فقط)
        self.assertIn(ai_query.GEMINI_DEFAULT_MODEL, http.calls[1]['url'])


class WhatsAppFormDateTests(SimpleTestCase):
    def test_default_date_is_computed_per_render(self):
        self.assertTrue(callable(WhatsAppAbsentForm.base_fields['date'].initial))
        self.assertEqual(WhatsAppAbsentForm()['date'].initial, timezone.localdate())


class ViewerPasswordTests(TestCase):
    def _form(self, password, username='viewer1'):
        return ViewerAccountForm({'username': username, 'password': password})

    def test_weak_passwords_are_rejected(self):
        for weak in ('12345678', 'password', 'viewer12'):         # أرقام فقط / شائعة / تشبه اسم المستخدم
            form = self._form(weak)
            self.assertFalse(form.is_valid(), weak)
            self.assertIn('password', form.errors, weak)

    def test_strong_password_is_accepted(self):
        self.assertTrue(self._form('Str0ng-pass-12345').is_valid())


class ExcelImportLimitsTests(_NoWarmup, TestCase):
    def test_long_cells_are_truncated_to_model_limits(self):
        import openpyxl
        from halaqat import excel_import
        from halaqat.models import Circle, Student, Teacher

        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        def add(title, header, row):
            ws = wb.create_sheet(title)
            ws.append(header)
            ws.append(row)

        add('الأساتذة', ['م', 'اسم الأستاذ', 'رقم الهاتف', 'المعرّف'],
            [1, 'أ' * 200, '9' * 30, None])
        add('الحلقات', ['م', 'اسم الحلقة', 'الأستاذ', 'عدد الطلاب', 'الوصف', 'ترتيب العرض', 'المعرّف', 'معرّف الأستاذ'],
            [1, 'ح' * 200, 'أ' * 200, 0, 'و' * 300, 0, None, None])
        add('الطلاب', ['م', 'اسم الطالب', 'الحلقة', 'الهاتف', 'ملاحظات', 'تاريخ الانضمام', 'تاريخ الميلاد',
                       'المعرّف', 'معرّف الحلقة'],
            [1, 'ط' * 200, 'ح' * 200, '1' * 30, 'ن' * 300, None, None, None, None])

        excel_import.import_workbook(wb)

        teacher = Teacher.objects.get()                            # أستاذ واحد: المطابقة بالاسم المقتطع تعمل
        self.assertEqual((len(teacher.name), len(teacher.phone)), (150, 20))
        circle = Circle.objects.get()
        self.assertEqual((len(circle.name), len(circle.description)), (150, 255))
        self.assertEqual(circle.teacher, teacher)
        student = Student.objects.get()
        self.assertEqual((len(student.name), len(student.phone), len(student.notes)), (150, 20, 255))
        self.assertEqual(student.circle, circle)


class AIKeySelectionTests(SimpleTestCase):
    GOOGLE = 'https://generativelanguage.googleapis.com/v1beta'

    def pick(self, base_url, **env):
        from masjid_taha import settings as project_settings
        with mock.patch.dict(os.environ, env, clear=True):
            return project_settings._pick_ai_key(base_url)

    def test_foreign_keys_are_never_sent_to_google(self):
        self.assertEqual(self.pick(self.GOOGLE, OPENAI_API_KEY='sk-x', ANTHROPIC_API_KEY='sk-ant'), ('', ''))

    def test_gemini_key_is_used_for_google(self):
        self.assertEqual(self.pick(self.GOOGLE, GEMINI_API_KEY='g-1'), ('g-1', 'GEMINI_API_KEY'))

    def test_provider_keys_match_their_own_provider(self):
        env = {'ANTHROPIC_API_KEY': 'a-1', 'OPENAI_API_KEY': 'o-1'}
        self.assertEqual(self.pick('https://api.anthropic.com', **env), ('a-1', 'ANTHROPIC_API_KEY'))
        self.assertEqual(self.pick('https://api.openai.com/v1', **env), ('o-1', 'OPENAI_API_KEY'))


class MalformedInputTests(_NoWarmup, TestCase):
    """طلبات يدوية بمعرّفات غير رقمية: كانت تنتهي بخطأ 500."""

    def setUp(self):
        User = get_user_model()
        self.client.force_login(User.objects.create_superuser('boss', password='Str0ng-pass-12345'))
        self.today = timezone.localdate().isoformat()
        self.teacher = Teacher.objects.create(name='الشيخ أحمد')
        self.circle = Circle.objects.create(name='حلقة', teacher=self.teacher)
        self.student = Student.objects.create(name='طالب نشط', circle=self.circle)

    def test_non_numeric_ids_get_400_not_500(self):
        resp = self.client.post(reverse('save_attendance', args=[self.circle.id]),
                                {'kind': 'student', 'entity_id': 'abc', 'status': 'present', 'date': self.today})
        self.assertEqual(resp.status_code, 400)
        course = Course.objects.create(name='دورة')
        for kind in ('student', 'teacher'):
            resp = self.client.post(reverse('save_course_attendance', args=[course.id]),
                                    {'kind': kind, 'entity_id': 'abc', 'status': 'present', 'date': self.today})
            self.assertEqual(resp.status_code, 400, kind)
        resp = self.client.post(reverse('save_teacher_attendance_general'),
                                {'entity_id': 'abc', 'status': 'present', 'date': self.today})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(reverse('teacher_link_set'), {'circle_id': 'abc'})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(reverse('teacher_link_set'), {'circle_id': self.circle.id, 'teacher_id': 'abc'})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(reverse('sort_students_add'), {'kind': 'student', 'name': 'x', 'circle_id': 'abc'})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(reverse('sort_students_add'), {'kind': 'link', 'name': 'x', 'circle_id': 'abc'})
        self.assertEqual(resp.status_code, 404)

    def test_bad_circle_or_course_param_does_not_crash(self):
        for name in ('absentees_list', 'export_attendance_csv'):
            self.assertEqual(self.client.get(reverse(name) + '?circle=abc').status_code, 200, name)
        self.assertEqual(self.client.get(reverse('export_course_attendance_csv') + '?course=abc').status_code, 200)

    def test_huge_age_filter_does_not_crash_stats(self):
        resp = self.client.get(reverse('stats_page') + '?age_min=5000&age_max=9999')
        self.assertEqual(resp.status_code, 200)

    def test_new_teacher_with_a_duplicated_name_does_not_crash(self):
        Teacher.objects.create(name='الشيخ أحمد')                  # الاسم مكرر بحكم التصميم
        resp = self.client.post(reverse('teacher_link_set'),
                                {'circle_id': self.circle.id, 'new_teacher_name': 'الشيخ أحمد'})
        self.assertEqual(resp.status_code, 200)

    def test_csv_export_skips_parked_students(self):
        Student.objects.create(name='طالب موضوع', circle=self.circle, parked_at=timezone.now())
        body = self.client.get(reverse('export_attendance_csv')).content.decode('utf-8')
        self.assertIn('طالب نشط', body)
        self.assertNotIn('طالب موضوع', body)

    def test_move_returns_the_target_circle_count(self):
        other = Circle.objects.create(name='حلقة ثانية')
        Student.objects.create(name='مقيم', circle=other)
        resp = self.client.post(reverse('sort_students_move'),
                                {'student_id': self.student.id, 'circle_id': other.id})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual((data['from']['count'], data['to']['count']), (0, 2))


class TeacherByNameTests(TestCase):
    def test_duplicate_names_do_not_break_get_or_create(self):
        first = Teacher.objects.create(name='الشيخ أحمد')
        Teacher.objects.create(name='الشيخ أحمد')
        self.assertEqual(Teacher.get_or_create_by_name(' الشيخ أحمد ').id, first.id)
        self.assertEqual(Teacher.objects.filter(name='الشيخ أحمد').count(), 2)      # لم يُنشأ ثالث
        self.assertEqual(Teacher.get_or_create_by_name('أستاذ جديد').name, 'أستاذ جديد')


class CirclesOverviewSubstituteTests(_NoWarmup, TestCase):
    def test_substitute_teacher_counts_on_the_substitute_day(self):
        today = timezone.localdate()
        main = Teacher.objects.create(name='الأساسي')
        sub = Teacher.objects.create(name='البديل')
        circle = Circle.objects.create(name='حلقة', teacher=main, substitute_teacher=sub, substitute_date=today)
        student = Student.objects.create(name='طالب', circle=circle)
        Attendance.objects.create(student=student, date=today, status='present')
        # الحلقة تبقى باسم أستاذها الأساسي حتى مع وجود بديل، فهو من يُسجَّل حضوره
        TeacherAttendance.objects.create(teacher=main, circle=circle, date=today, status='present')
        cache_utils.invalidate_all()
        card = views._circles_overview()['circle_cards'][0]
        self.assertEqual(card['card_status'], 'complete')
        self.assertEqual((card['progress_recorded'], card['progress_total']), (2, 2))


class WhatsAppTemplateTests(SimpleTestCase):
    def _form(self, message):
        return WhatsAppAbsentForm({'date': '2026-11-25', 'circle': '', 'message': message})

    def test_valid_templates_pass(self):
        self.assertTrue(self._form('غاب {student_name} يوم {date}').is_valid())
        self.assertTrue(self._form('{{حرفي}} {week_absences:02d}').is_valid())

    def test_broken_templates_are_rejected_with_a_message(self):
        for bad in ('غاب {student}', 'قوس مفتوح {', '{0}'):
            form = self._form(bad)
            self.assertFalse(form.is_valid(), bad)
            self.assertIn('message', form.errors, bad)


class WhatsAppAbsentSendTests(_NoWarmup, TestCase):
    def setUp(self):
        User = get_user_model()
        self.client.force_login(User.objects.create_superuser('boss', password='Str0ng-pass-12345'))
        self.day = timezone.localdate()
        self.circle = Circle.objects.create(name='حلقة')
        self.no_phone = Student.objects.create(name='بلا رقم', circle=self.circle, phone='-')
        self.with_phone = Student.objects.create(name='برقم', circle=self.circle, phone='0942123456')
        for student in (self.no_phone, self.with_phone):
            Attendance.objects.create(student=student, date=self.day, status='absent')

    @mock.patch('halaqat.views.time.sleep')
    @mock.patch('halaqat.views.send_telegram_message')
    @mock.patch('halaqat.views.send_whatsapp_text', return_value=True)
    @mock.patch('halaqat.views.normalize_chat_id', side_effect=lambda phone: '966' + phone.lstrip('0') + '@c.us')
    def test_dash_phone_is_skipped_not_reported_as_failed(self, _norm, send_wa, send_tg, _sleep):
        views._send_whatsapp_absent_messages(self.day, None, 'غاب {student_name}')
        send_wa.assert_called_once()
        summary = send_tg.call_args[0][0]
        self.assertIn('\u274c فشل في كل الأرقام: لا يوجد', summary)
        self.assertIn('\u23ed أرقام ناقصة/غير صالحة: بلا رقم', summary)

    @mock.patch('halaqat.views.connections')
    @mock.patch('halaqat.views.send_telegram_message')
    def test_worker_entry_survives_errors_and_releases_the_lock(self, send_tg, conns):
        views._WHATSAPP_SEND_LOCK.acquire()
        try:
            with mock.patch.object(views, '_send_whatsapp_absent_messages', side_effect=RuntimeError('boom')):
                views._queue_whatsapp_absent_messages(self.day, None, 'x')       # لا يرفع الاستثناء
            self.assertTrue(views._WHATSAPP_SEND_LOCK.acquire(blocking=False))     # القفل حُرِّر
        finally:
            views._WHATSAPP_SEND_LOCK.release()
        self.assertIn('تعذّر', send_tg.call_args[0][0])
        conns.close_all.assert_called_once()

    def _post(self):
        return self.client.post(reverse('admin_panel'), {
            'submit_whatsapp_absent': '1', 'date': self.day.isoformat(), 'circle': '',
            'message': 'غاب {student_name}'})

    def _preview_token(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        return response.context['token']

    def test_submit_is_preview_only_and_confirmation_queues_selected(self):
        with mock.patch('halaqat.views.threading.Thread') as thread_cls:
            token = self._preview_token()
            thread_cls.assert_not_called()
            response = self.client.post(reverse('admin_panel'), {
                'confirm_whatsapp_absent': '1', 'preview_token': token,
                'recipients': [str(self.with_phone.pk)],
            })
        try:
            self.assertRedirects(response, reverse('admin_panel'), fetch_redirect_response=False)
            thread_cls.return_value.start.assert_called_once()
            self.assertEqual(thread_cls.call_args.kwargs['args'][3], [self.with_phone.pk])
        finally:
            views._WHATSAPP_SEND_LOCK.release()

    def test_preview_displays_number_and_label_without_sending(self):
        self.with_phone.phone_label = 'والد الطالب'
        self.with_phone.save()
        with mock.patch('halaqat.views.threading.Thread') as worker:
            response = self._post()
        self.assertContains(response, self.with_phone.name)
        self.assertContains(response, 'والد الطالب')
        self.assertContains(response, self.with_phone.phone)
        self.assertContains(response, 'name="recipients"')
        worker.assert_not_called()

    def test_selected_ids_only_are_sent_and_changed_phones_are_skipped(self):
        selected = Student.objects.create(name='مختار', circle=self.circle, phone='0933333333')
        Attendance.objects.create(student=selected, date=self.day, status='absent')
        expected = {'id': selected.pk, 'name': selected.name, 'circle': self.circle.name,
                    'circle_id': self.circle.pk, 'phones': selected.phones(),
                    'entries': selected.phone_entries()}
        with mock.patch('halaqat.views.send_whatsapp_text', return_value=True) as send, \
             mock.patch('halaqat.views.whatsapp_number_available', return_value=True), \
             mock.patch('halaqat.views.send_telegram_message'), \
             mock.patch('halaqat.views.time.sleep'):
            views._send_whatsapp_absent_messages(self.day, None, 'غاب {student_name}',
                                                 [selected.pk], {str(selected.pk): expected})
            send.assert_called_once()
            self.assertIn('963933333333', send.call_args.args[0])
            send.reset_mock()
            selected.phone_label = 'صفة جديدة بعد المعاينة'
            selected.save()
            views._send_whatsapp_absent_messages(self.day, None, 'غاب {student_name}',
                                                 [selected.pk], {str(selected.pk): expected})
            send.assert_not_called()

    def test_preview_cannot_be_confirmed_twice(self):
        token = self._preview_token()
        payload = {'confirm_whatsapp_absent': '1', 'preview_token': token,
                   'recipients': [str(self.with_phone.pk)]}
        with mock.patch('halaqat.views.threading.Thread') as worker:
            self.client.post(reverse('admin_panel'), payload)
            self.assertEqual(worker.return_value.start.call_count, 1)
            views._WHATSAPP_SEND_LOCK.release()  # يحاكي انتهاء الخيط
            self.client.post(reverse('admin_panel'), payload)
            self.assertEqual(worker.return_value.start.call_count, 1)

    def test_selection_is_rejected_when_sending_is_busy(self):
        token = self._preview_token()
        views._WHATSAPP_SEND_LOCK.acquire()
        try:
            with mock.patch('halaqat.views.threading.Thread') as thread_cls:
                response = self.client.post(reverse('admin_panel'), {
                    'confirm_whatsapp_absent': '1', 'preview_token': token,
                    'recipients': [str(self.with_phone.pk)],
                })
            self.assertRedirects(response, reverse('admin_panel'), fetch_redirect_response=False)
            thread_cls.assert_not_called()
        finally:
            views._WHATSAPP_SEND_LOCK.release()

    def test_changed_number_or_extra_id_cannot_be_confirmed(self):
        token = self._preview_token()
        self.with_phone.phone = '0999999999'
        self.with_phone.save()
        with mock.patch('halaqat.views.threading.Thread') as thread_cls:
            self.client.post(reverse('admin_panel'), {
                'confirm_whatsapp_absent': '1', 'preview_token': token,
                'recipients': [str(self.with_phone.pk)],
            })
            thread_cls.assert_not_called()
            self.client.post(reverse('admin_panel'), {
                'confirm_whatsapp_absent': '1', 'preview_token': token,
                'recipients': ['999999'],
            })
            thread_cls.assert_not_called()


def _ok_response(args=None):
    args = args or {'subject': 'students'}
    return _FakeResponse(200, {'candidates': [{'content': {'parts': [
        {'functionCall': {'name': ai_query.TOOL_NAME, 'args': args}}]}}]})


class GeminiResilienceTests(SimpleTestCase):
    """أوقفت Google النماذج 1.5 و2.0 وحصرت 2.5 بالمشاريع القديمة: الكود يجب أن يجد نموذجاً صالحاً بنفسه."""
    TODAY = datetime.date(2026, 11, 26)
    GOOGLE = 'https://generativelanguage.googleapis.com/v1beta'

    def setUp(self):
        ai_query._MODEL_OVERRIDE.clear()
        ai_query._NO_THINKING.clear()
        self.addCleanup(ai_query._MODEL_OVERRIDE.clear)
        self.addCleanup(ai_query._NO_THINKING.clear)
        patcher = mock.patch('halaqat.ai_query.time.sleep')            # لا انتظار حقيقي بين المحاولات
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, http, model='gemini-2.5-flash'):
        return ai_query.ask_llm('q', self.TODAY, ['حلقة'], 'KEY', model, http=http, base_url=self.GOOGLE)

    @staticmethod
    def model_of(call):
        return call['url'].split('/models/')[1].split(':')[0]

    def test_request_config_follows_the_model_generation(self):
        def config(model, **kw):
            return ai_query.build_request_body('q', self.TODAY, ['ح'], model, kind='gemini', **kw)['generationConfig']
        self.assertEqual(config('gemini-3.8-flash'), {'maxOutputTokens': 4096, 'thinkingConfig': {'thinkingLevel': 'low'}})
        self.assertEqual(config('gemini-flash-latest', thinking=False), {'maxOutputTokens': 4096})
        self.assertEqual(config('gemini-2.5-flash'), {'temperature': 0, 'maxOutputTokens': 1024})

    def test_unavailable_model_falls_back_through_current_models_and_is_remembered(self):
        http = _FakeHttp(_FakeResponse(404), _FakeResponse(404), _ok_response())
        self.assertEqual(self.ask(http), {'subject': 'students'})
        self.assertEqual([self.model_of(c) for c in http.calls],
                         ['gemini-2.5-flash', 'gemini-flash-latest', 'gemini-3.8-flash'])
        http2 = _FakeHttp(_ok_response())                                  # السؤال التالي لا يجرّب الميّت
        self.ask(http2)
        self.assertEqual([self.model_of(c) for c in http2.calls], ['gemini-3.8-flash'])
        self.assertEqual(ai_query.resolved_model(self.GOOGLE, 'gemini-2.5-flash'), 'gemini-3.8-flash')

    def test_models_listing_is_the_last_resort(self):
        static_404s = 1 + len([m for m in ai_query.GEMINI_FALLBACK_MODELS if m != 'gemini-2.5-flash'])
        http = _FakeHttp(*([_FakeResponse(404)] * static_404s), _ok_response(),
                         models=['gemini-3.9-flash', 'gemini-3.9-flash-image-preview'])
        self.ask(http)
        self.assertEqual(self.model_of(http.calls[-1]), 'gemini-3.9-flash')

    def test_everything_unavailable_gives_a_clear_error(self):
        with self.assertRaises(ai_query.AssistantError) as ctx:
            self.ask(_FakeHttp(*([_FakeResponse(404)] * 30)))
        self.assertEqual(ctx.exception.code, 'not_found')
        self.assertIn('gemini-flash-latest', ctx.exception.message)

    def test_transient_failures_are_retried_once(self):
        class ReadTimeout(Exception):
            pass
        self.assertEqual(self.ask(_FakeHttp(ReadTimeout('slow'), _ok_response()), 'gemini-3.8-flash'),
                         {'subject': 'students'})
        self.assertEqual(self.ask(_FakeHttp(_FakeResponse(503), _ok_response()), 'gemini-3.8-flash'),
                         {'subject': 'students'})

    def test_persistent_failures_report_the_right_reason(self):
        class ReadTimeout(Exception):
            pass
        cases = (((ReadTimeout('a'), ReadTimeout('b')), 'timeout'),
                 ((ConnectionError('a'), ConnectionError('b')), 'network'),
                 ((_FakeResponse(503), _FakeResponse(503)), 'api'))
        for responses, code in cases:
            with self.assertRaises(ai_query.AssistantError) as ctx:
                self.ask(_FakeHttp(*responses), 'gemini-3.8-flash')
            self.assertEqual(ctx.exception.code, code)

    def test_model_that_rejects_thinking_is_retried_without_it(self):
        rejected = _FakeResponse(400, {'error': {'message': 'Thinking level low is not supported for this model'}})
        http = _FakeHttp(rejected, _ok_response())
        self.assertEqual(self.ask(http, 'gemini-3.8-flash'), {'subject': 'students'})
        self.assertIn('thinkingConfig', http.calls[0]['json']['generationConfig'])
        self.assertNotIn('thinkingConfig', http.calls[1]['json']['generationConfig'])


@override_settings(TIME_ZONE='Asia/Riyadh')
class SqliteImportTests(TestCase):
    """ملف SQLite بتواريخ بصيغ مختلفة كان يُنتج date=NULL فيفشل الاستيراد بخطأ NOT NULL غامض."""

    def _make_file(self, attendance_rows):
        import sqlite3
        import tempfile
        fd, path = tempfile.mkstemp(suffix='.sqlite3')
        os.close(fd)
        self.addCleanup(os.remove, path)
        con = sqlite3.connect(path)
        con.executescript("""
            CREATE TABLE halaqat_teacher (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE halaqat_circle (id INTEGER PRIMARY KEY, name TEXT, teacher_id INTEGER);
            CREATE TABLE halaqat_student (id INTEGER PRIMARY KEY, name TEXT, circle_id INTEGER, joined_at TEXT);
            CREATE TABLE halaqat_attendance (id INTEGER PRIMARY KEY, student_id INTEGER, circle_id INTEGER,
                                             date, status TEXT, recorded_at TEXT);
        """)
        con.execute("INSERT INTO halaqat_teacher VALUES (1, 'الشيخ أحمد')")
        con.execute("INSERT INTO halaqat_circle VALUES (7, 'حلقة', 1)")
        con.execute("INSERT INTO halaqat_student VALUES (1, 'محمد', 7, '2026-01-05T10:30:00+00:00')")
        con.executemany("INSERT INTO halaqat_attendance VALUES (?, 1, 7, ?, 'present', ?)", attendance_rows)
        con.commit()
        con.close()
        return path

    def test_mixed_date_formats_import_correctly_and_original_timestamps_survive(self):
        utc = datetime.timezone.utc
        riyadh_midnight_ms = int(datetime.datetime(2026, 7, 25, 21, 0, tzinfo=utc).timestamp() * 1000)
        path = self._make_file([
            (1, riyadh_midnight_ms, '2026-07-26 08:00:00'),      # epoch بالميلي ثانية (تصدير بعض الأدوات)
            (2, '27/07/2026', '2026-07-27 08:00:00'),            # يوم/شهر/سنة
            (3, '2026-07-28 00:00:00', '2026-07-28 08:00:00'),   # تاريخ بوقت
            (4, 20260729, '2026-07-29 08:00:00'),                # YYYYMMDD
            (5, '٣٠/٠٧/٢٠٢٦', '2026-07-30 08:00:00'),            # أرقام عربية
        ])
        counts = sqlite_transfer.import_from_file(path, force=True)
        self.assertEqual(counts['halaqat_attendance'], 5)
        self.assertEqual(list(Attendance.objects.order_by('id').values_list('date', flat=True)),
                         [datetime.date(2026, 7, day) for day in (26, 27, 28, 29, 30)])
        # أختام الوقت الأصلية لا تُستبدل بوقت الاستيراد (auto_now_add / auto_now)
        self.assertEqual(Student.objects.get().joined_at, datetime.datetime(2026, 1, 5, 10, 30, tzinfo=utc))
        self.assertEqual(Attendance.objects.get(pk=1).recorded_at, datetime.datetime(2026, 7, 26, 8, 0, tzinfo=utc))

    def test_unparseable_or_missing_required_date_aborts_clearly_and_rolls_back(self):
        Teacher.objects.create(name='قديم')                       # يجب أن يبقى: المعاملة تتراجع كلها
        for bad in ('ليس تاريخاً', None):
            path = self._make_file([(1, bad, '2026-07-26 08:00:00')])
            with self.assertRaises(ValueError) as ctx:
                sqlite_transfer.import_from_file(path, force=True)
            message = str(ctx.exception)
            self.assertIn('halaqat_attendance.date', message)
            self.assertIn(repr(bad), message)
            self.assertEqual(list(Teacher.objects.values_list('name', flat=True)), ['قديم'])
            self.assertEqual(Attendance.objects.count(), 0)


class StatsEnrolledOnlyTests(TestCase):
    """الإحصاءات تخصّ الطلاب المسنَدين لحلقة فقط، وتتبع حلقة الطالب الحالية لا القديمة.

    يعالج هذا الاختبار بلاغ المستخدم: بعد تعديل حلقات الطلاب اختلّت الأرقام،
    فكان المنتقل يُحتسب على حلقته القديمة، والمفصول/المنتظر/الموقوف يدخلون في المجاميع.
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        User = get_user_model()
        self.user = User.objects.create_superuser('statsuite', password='pass12345')
        self.client = Client()
        self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.teacher = Teacher.objects.create(name='أ. اختبار')
        self.a = Circle.objects.create(name='حلقة ألف', teacher=self.teacher, display_order=1)
        self.b = Circle.objects.create(name='حلقة باء', teacher=self.teacher, display_order=2)
        self.days = [self.today - datetime.timedelta(days=i) for i in (1, 2, 3)]
        cache_utils.invalidate_stats()

    def _att(self, student, circle, status='present', days=None):
        for d in (days if days is not None else self.days):
            Attendance.objects.create(student=student, date=d, status=status)

    def _people(self, scope=None):
        from django.http import HttpRequest, QueryDict
        req = HttpRequest()
        req.GET = QueryDict(f'scope={scope}' if scope else '')
        ctx = views._stats_context(req, paginate=False)
        return ctx, {p['name']: p for p in ctx['students_stats']['people']}

    def test_withdrawn_waiting_parked_are_excluded(self):
        inside = Student.objects.create(name='داخل', circle=self.a)
        self._att(inside, self.a)
        gone = Student.objects.create(name='طالب_مسحوب', circle=None, withdrawn_at=timezone.now())
        self._att(gone, self.a, status='absent')
        waiting = Student.objects.create(name='طالب_منتظر', circle=None, waiting_since=timezone.now())
        parked = Student.objects.create(name='طالب_موقوف', circle=None, parked_at=timezone.now())
        self._att(parked, self.a)
        cache_utils.invalidate_stats()

        ctx, people = self._people()
        self.assertEqual(set(people), {'داخل'})
        # المجاميع نفسها لا تحوي سجلات المستبعَدين
        self.assertEqual(ctx['students_stats']['people'][0]['expected'], len(self.days))
        self.assertEqual(ctx['sabr_stats']['students'], 1)

    def test_moved_student_appears_under_current_circle_only(self):
        stayer = Student.objects.create(name='مقيم', circle=self.a)
        mover = Student.objects.create(name='منتقل', circle=self.a)
        self._att(stayer, self.a)
        self._att(mover, self.a)          # سجلاته وُلدت وهو في «ألف»
        mover.circle = self.b             # ثم انتقل إلى «باء»
        mover.save()
        cache_utils.invalidate_stats()

        _, in_a = self._people(self.a.id)
        _, in_b = self._people(self.b.id)
        self.assertEqual(set(in_a), {'مقيم'})
        self.assertEqual(set(in_b), {'منتقل'})   # كان يظهر سابقاً تحت «ألف»
        # حضوره التاريخي لم يُفقد بعد النقل
        self.assertEqual(in_b['منتقل']['present'], len(self.days))

    def test_move_endpoint_invalidates_cached_stats(self):
        """`Student.save()` يُطلق إشارة، لكن `.update()` لا يُطلقها — فنتأكد من الإبطال الفعلي."""
        stayer = Student.objects.create(name='مقيم', circle=self.a)
        mover = Student.objects.create(name='منتقل', circle=self.a)
        self._att(stayer, self.a)
        self._att(mover, self.a)
        cache_utils.invalidate_stats()

        _, before = self._people(self.a.id)      # يملأ الكاش
        self.assertEqual(set(before), {'مقيم', 'منتقل'})

        resp = self.client.post('/admin-panel/sort-students/move/',
                                {'student_id': mover.id, 'circle_id': self.b.id})
        self.assertEqual(resp.status_code, 200)

        _, after_a = self._people(self.a.id)     # بلا إبطال يدوي
        self.assertEqual(set(after_a), {'مقيم'})
        _, after_b = self._people(self.b.id)
        self.assertEqual(set(after_b), {'منتقل'})

    def test_stats_page_and_pdf_exclude_non_enrolled(self):
        inside = Student.objects.create(name='داخل', circle=self.a)
        self._att(inside, self.a)
        gone = Student.objects.create(name='طالب_مسحوب', circle=None, withdrawn_at=timezone.now())
        self._att(gone, self.a)
        waiting = Student.objects.create(name='طالب_منتظر', circle=None, waiting_since=timezone.now())
        cache_utils.invalidate_stats()

        html = self.client.get('/stats/').content.decode()
        self.assertIn('داخل', html)
        for hidden in ('طالب_مسحوب', 'طالب_منتظر'):
            self.assertNotIn(hidden, html)
        pdf = self.client.get('/stats/pdf/')
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf['Content-Type'], 'application/pdf')


class AttendanceFollowsStudentTests(TestCase):
    """سجل الحضور/التسميع مرتبط بالطالب وحده — لا بالحلقة.

    بلاغ المستخدم: بعد نقل طالب بين حلقتين لم تظهر إحصاءاته القديمة، وبقي مؤشر
    اكتمال الحضور مرتبطاً بالرقم القديم للحلقة.
    """

    def setUp(self):
        from django.test import Client
        User = get_user_model()
        self.user = User.objects.create_superuser('unlinkuser', password='pass12345')
        self.client = Client()
        self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.t = Teacher.objects.create(name='أ. اختبار')
        self.a = Circle.objects.create(name='حلقة ح', teacher=self.t, display_order=1)
        self.b = Circle.objects.create(name='حلقة ط', teacher=self.t, display_order=2)
        self.days = [self.today - datetime.timedelta(days=i) for i in (1, 2, 3)]
        cache_utils.invalidate_stats()

    def test_record_has_no_circle_field(self):
        """التصميم المطلوب: لا حقل حلقة في سجل الحضور ولا في التسميع."""
        self.assertNotIn('circle', [f.name for f in Attendance._meta.get_fields()])
        self.assertNotIn('circle', [f.name for f in Recitation._meta.get_fields()])

    def test_moved_student_keeps_old_numbers_in_new_circle(self):
        s = Student.objects.create(name='ناقل', circle=self.a, phone='0944111111')
        for d in self.days:
            Attendance.objects.create(student=s, date=d, status='present')
        s.circle = self.b
        s.save()
        cache_utils.invalidate_stats()

        from django.http import HttpRequest, QueryDict
        def people(scope):
            r = HttpRequest(); r.GET = QueryDict(f'scope={scope}')
            return {p['name']: p for p in views._stats_context(r, paginate=False)['students_stats']['people']}

        in_a, in_b = people(self.a.id), people(self.b.id)
        self.assertEqual(set(in_a), set())                 # لا يظهر في حلقته القديمة
        self.assertEqual(set(in_b), {'ناقل'})
        self.assertEqual(in_b['ناقل']['present'], 3)       # أرقامه القديمة ظهرت في الجديدة
        self.assertEqual(in_b['ناقل']['expected'], 3)

    def test_completion_indicator_uses_current_student_count(self):
        s1 = Student.objects.create(name='ث١', circle=self.a)
        s2 = Student.objects.create(name='ث٢', circle=self.a)
        s3 = Student.objects.create(name='ث٣', circle=self.a)
        Attendance.objects.create(student=s1, date=self.today, status='present')
        Attendance.objects.create(student=s2, date=self.today, status='present')
        Attendance.objects.create(student=s3, date=self.today, status='present')
        self.assertTrue(self.a.attendance_progress(self.today)['complete']
                        or self.a.attendance_progress(self.today)['total'] == 4)

        s3.circle = self.b           # الانتقال يقلّص عدد «ألف» فوراً
        s3.save()
        # «ألف»: طالبان + الأستاذ = 3 ؛ «باء»: طالب واحد + الأستاذ = 2
        prog_a = self.a.attendance_progress(self.today)
        self.assertEqual(prog_a['total'], 3)
        self.assertEqual(self.b.attendance_progress(self.today)['total'], 2)
        # المؤشر يتبع العدد الحالي: بعد النقل صار سجلا اليوم 3 في «ألف» وطالبها 2 ⇒ اكتمل
        self.assertEqual(prog_a['recorded'], 2)
        # الأستاذ لم يُسجَّل بعد ⇒ 2 من 3، غير مكتمل (المهم أن المقام صار العدد الحالي لا القديم)
        self.assertFalse(prog_a['complete'])


    def test_circle_session_days_follow_current_students(self):
        s = Student.objects.create(name='يوم', circle=self.a)
        Attendance.objects.create(student=s, date=self.days[0], status='present')
        self.assertIn(self.days[0], self.a.session_days())
        s.circle = self.b
        s.save()
        self.assertNotIn(self.days[0], self.a.session_days())   # خرجت معه
        self.assertIn(self.days[0], self.b.session_days())


class StudentAltPhonesTests(TestCase):
    """الأرقام الاحتياطية: العمودان، والترتيب، وتجربة الرقم التالي عند التعذّر."""

    def setUp(self):
        self.circle = Circle.objects.create(name='حلقة أرقام')
        self.day = timezone.localdate()

    def test_phones_order_skips_dashes_and_duplicates(self):
        s = Student.objects.create(name='أرقام', circle=self.circle,
                                   phone='0944111111', phone_alt1='-', phone_alt2='0944111111')
        self.assertEqual(s.phones(), ['0944111111'])
        s.phone_alt1 = '0955222222'
        s.phone_alt2 = '0966333333'
        self.assertEqual(s.phones(), ['0944111111', '0955222222', '0966333333'])

    def test_whatsapp_tries_next_number_when_first_fails(self):
        s = Student.objects.create(name='متعدد', circle=self.circle,
                                   phone='0944111111', phone_alt1='0955222222')
        Attendance.objects.create(student=s, date=self.day, status='absent')
        tried = []

        def fake_send(chat_id, text):
            tried.append(chat_id)
            return chat_id == '963955222222@c.us'      # الأول يفشل، الثاني ينجح

        with mock.patch.object(views, 'send_whatsapp_text', fake_send), \
             mock.patch.object(views, 'whatsapp_number_available', lambda cid: None), \
             mock.patch.object(views, 'send_telegram_message', lambda t: None), \
             mock.patch.object(views.time, 'sleep', lambda n: None):
            views._send_whatsapp_absent_messages(self.day, None, 'مرحبا {student_name}')

        self.assertEqual(tried, ['963944111111@c.us', '963955222222@c.us'])

    def test_number_not_on_whatsapp_is_skipped_immediately(self):
        s = Student.objects.create(name='غير_واتساب', circle=self.circle,
                                   phone='0944111111', phone_alt1='0955222222')
        Attendance.objects.create(student=s, date=self.day, status='absent')
        sent = []

        def fake_check(chat_id):
            return False if chat_id == '963944111111@c.us' else None

        with mock.patch.object(views, 'send_whatsapp_text', lambda c, t: sent.append(c) or True), \
             mock.patch.object(views, 'whatsapp_number_available', fake_check), \
             mock.patch.object(views, 'send_telegram_message', lambda t: None), \
             mock.patch.object(views.time, 'sleep', lambda n: None):
            views._send_whatsapp_absent_messages(self.day, None, 'مرحبا {student_name}')

        self.assertEqual(sent, ['963955222222@c.us'])   # الأول مستبعَد بالفحص، لم يُرسل له


class TeacherAccountScopeTests(TestCase):
    """حساب الأستاذ يرى حلقاته فقط، والمدير يرى الكل."""

    def setUp(self):
        from django.test import Client
        User = get_user_model()
        self.admin = User.objects.create_superuser('scopeadmin', password='pass12345')
        self.t1 = Teacher.objects.create(name='أ. واحد')
        self.t2 = Teacher.objects.create(name='أ. اثنان')
        self.c1 = Circle.objects.create(name='حلقة س', teacher=self.t1, display_order=1)
        self.c2 = Circle.objects.create(name='حلقة ص', teacher=self.t2, display_order=2)
        self.acc_user = User.objects.create_user('teachacc', password='pass12345')
        from halaqat.models import TeacherAccount
        TeacherAccount.objects.create(user=self.acc_user, teacher=self.t1)
        self.c_admin = Client(); self.c_admin.force_login(self.admin)
        self.c_t = Client(); self.c_t.force_login(self.acc_user)
        cache_utils.invalidate_reference()

    def test_teacher_sees_only_own_circles(self):
        home = self.c_t.get('/home/').content.decode()
        self.assertIn(self.c1.name, home)
        self.assertNotIn(self.c2.name, home)

    def test_teacher_cannot_open_other_circle(self):
        r = self.c_t.get(f'/circles/{self.c2.id}/')
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c_t.get(f'/circles/{self.c1.id}/').status_code, 200)

    def test_admin_sees_everything(self):
        home = self.c_admin.get('/home/').content.decode()
        self.assertIn(self.c1.name, home)
        self.assertIn(self.c2.name, home)

    def test_stats_scope_list_respects_teacher(self):
        html = self.c_t.get('/stats/').content.decode()
        self.assertIn(f'value="{self.c1.id}"', html)
        self.assertNotIn(f'value="{self.c2.id}"', html)


class PhoneExportImportTests(TestCase):
    """تصدير جهات الاتصال وExcel، واستيراد الأرقام."""

    def setUp(self):
        from django.test import Client
        User = get_user_model()
        self.user = User.objects.create_superuser('phoneadmin', password='pass12345')
        self.client = Client(); self.client.force_login(self.user)
        self.circle = Circle.objects.create(name='حلقة هواتف')
        self.s1 = Student.objects.create(name='ه١', circle=self.circle, phone='0944111111')
        self.s2 = Student.objects.create(name='ه٢', circle=self.circle)

    def test_vcf_has_all_numbers(self):
        self.s1.phone_alt1 = '0955222222'
        self.s1.save()
        r = self.client.get('/admin-panel/phones/export/vcf/')
        body = r.content.decode()
        self.assertEqual(r['Content-Type'], 'text/vcard; charset=utf-8')
        self.assertIn('BEGIN:VCARD', body)
        self.assertIn('0944111111', body)
        self.assertIn('0955222222', body)

    def test_xlsx_roundtrip_updates_phones(self):
        import io
        from openpyxl import load_workbook
        r = self.client.get('/admin-panel/phones/export/xlsx/')
        wb = load_workbook(io.BytesIO(r.content))
        ws = wb.active
        headers = [c.value for c in ws[1]]
        self.assertIn('رقم احتياطي ١', headers)
        for row in ws.iter_rows(min_row=2):
            if row[1].value == 'ه٢':
                row[3].value = '0955000000'
                row[4].value = '0966000000'
        buf = io.BytesIO(); wb.save(buf); buf.seek(0); buf.name = 'p.xlsx'
        resp = self.client.post('/admin-panel/phones/', {'import_phones': '1', 'file': buf})
        self.assertEqual(resp.status_code, 200)
        self.s2.refresh_from_db()
        self.assertEqual(self.s2.phone, '0955000000')
        self.assertEqual(self.s2.phone_alt1, '0966000000')

    def test_import_does_not_clear_empty_cells(self):
        import io
        from openpyxl import load_workbook
        r = self.client.get('/admin-panel/phones/export/xlsx/')
        wb = load_workbook(io.BytesIO(r.content))
        ws = wb.active
        for row in ws.iter_rows(min_row=2):
            if row[1].value == 'ه١':
                row[3].value = None          # فارغ ⇒ لا يُمسح
                row[4].value = '0955111222'
        buf = io.BytesIO(); wb.save(buf); buf.seek(0); buf.name = 'p.xlsx'
        self.client.post('/admin-panel/phones/', {'import_phones': '1', 'file': buf})
        self.s1.refresh_from_db()
        self.assertEqual(self.s1.phone, '0944111111')
        self.assertEqual(self.s1.phone_alt1, '0955111222')

    def test_waiting_and_withdrawn_students_not_exported(self):
        Student.objects.create(name='ه_منتظر', circle=None, waiting_since=timezone.now())
        Student.objects.create(name='ه_مسحوب', circle=None, withdrawn_at=timezone.now())
        body = self.client.get('/admin-panel/phones/export/vcf/').content.decode()
        self.assertNotIn('ه_منتظر', body)
        self.assertNotIn('ه_مسحوب', body)


class RecitationCircleTagsTests(TestCase):
    """«الدورات القرآنية»: تاغات صغيرة للحلقات بدل البطاقات الكبيرة فوق الأسماء."""

    def setUp(self):
        from django.test import Client
        User = get_user_model()
        self.user = User.objects.create_superuser('tagsuser', password='pass12345')
        self.client = Client(); self.client.force_login(self.user)
        self.c = Circle.objects.create(name='حلقة تاغ')
        Student.objects.create(name='طالب_تاغ', circle=self.c)
        cache_utils.invalidate_reference()

    def test_circle_tags_replace_big_cards(self):
        html = self.client.get('/recitation/').content.decode()
        self.assertIn('class="circle-tags"', html)
        self.assertIn('class="ctag', html)
        self.assertNotIn('class="circle-card', html)
        self.assertNotIn('class="circles-grid"', html)


class WithdrawnExcludedEverywhereTests(TestCase):
    """المفصولون وقائمة الانتظار والموقوفون خارج **كل** إحصاء وعدد وقائمة.

    طلب المستخدم: «اجعل كافة الإحصائيات على الطلاب الموجودين الآن بقاعدة البيانات،
    لا داعي للطلاب المفصولين». الفصل لا يحذف سجل الطالب، فكان يُظهر في أعداد
    الحلقات والدورات وصفحاتهما وتصدير الدورات.
    """

    def setUp(self):
        from django.test import Client
        from halaqat.models import Course, CourseAttendance, Sabr
        User = get_user_model()
        self.user = User.objects.create_superuser('excluser', password='pass12345')
        self.client = Client(); self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.days = [self.today - datetime.timedelta(days=i) for i in (1, 2, 3)]
        self.teacher = Teacher.objects.create(name='أ. استبعاد')
        self.circle = Circle.objects.create(name='حلقة استبعاد', teacher=self.teacher, display_order=1)
        self.other = Circle.objects.create(name='حلقة أخرى', teacher=self.teacher, display_order=2)

        self.inside = Student.objects.create(name='حاضر_داخل', circle=self.circle)
        for d in self.days:
            Attendance.objects.create(student=self.inside, date=d, status='present')
        Sabr.objects.create(student=self.inside, date=self.today)

        self.gone = Student.objects.create(name='مسحوب_كليا', circle=self.circle)
        for d in self.days:
            Attendance.objects.create(student=self.gone, date=d, status='present')
        Sabr.objects.create(student=self.gone, date=self.today)
        self.gone.withdraw(reason='اختبار')

        self.waiter = Student.objects.create(name='منتظر_كليا', circle=None,
                                             waiting_since=timezone.now())
        self.parked = Student.objects.create(name='موقوف_كليا', circle=None, parked_at=timezone.now())

        self.course = Course.objects.create(name='دورة استبعاد')
        self.course.teachers.add(self.teacher)
        self.course.students.add(self.inside, self.gone)
        CourseAttendance.objects.create(student=self.inside, course=self.course,
                                        date=self.today, status='present')
        CourseAttendance.objects.create(student=self.gone, course=self.course,
                                        date=self.today, status='present')
        cache_utils.invalidate_all()

    def _assert_clean(self, text, label):
        for name in ('مسحوب_كليا', 'منتظر_كليا', 'موقوف_كليا'):
            self.assertNotIn(name, text, msg=f'ظهر «{name}» في {label}')

    # ── الأعداد ──
    def test_counts_exclude_not_enrolled(self):
        self.assertEqual(self.circle.current_student_count(), 1)
        self.assertEqual(self.circle.student_count, 1)
        self.assertEqual(self.course.current_student_count(), 1)
        self.assertEqual(self.course.student_count, 1)

    def test_circle_page_lists_only_enrolled(self):
        html = self.client.get(f'/circles/{self.circle.id}/').content.decode()
        self.assertIn('حاضر_داخل', html)
        self._assert_clean(html, 'صفحة الحلقة')

    def test_course_page_lists_only_enrolled(self):
        html = self.client.get(f'/courses/{self.course.id}/').content.decode()
        self.assertIn('حاضر_داخل', html)
        self._assert_clean(html, 'صفحة الدورة')

    def test_course_csv_excludes_not_enrolled(self):
        body = self.client.get('/export/course-attendance/').content.decode()
        self.assertIn('حاضر_داخل', body)
        self._assert_clean(body, 'CSV الدورات')

    # ── الإحصاءات ──
    def test_stats_page_and_sources_exclude_not_enrolled(self):
        html = self.client.get('/stats/').content.decode()
        self.assertIn('حاضر_داخل', html)
        self._assert_clean(html, 'صفحة الإحصاءات')
        # أرقام المصادر لا تحوي سجلات المفصول (3 أيام للداخل فقط لا 6)
        import json
        import re as _re
        m = _re.search(r'id="students-sources"[^>]*>(.*?)</script>', html, _re.S)
        sources = json.loads(m.group(1)) if m else []
        circle_src = next((s for s in sources if s['label'] == self.circle.name), None)
        self.assertIsNotNone(circle_src)
        self.assertEqual(circle_src['total'], len(self.days))

    def test_sabr_stats_exclude_not_enrolled(self):
        from django.http import HttpRequest
        ctx = views._stats_context(HttpRequest(), paginate=False)
        self.assertEqual(ctx['sabr_stats']['students'], 1)      # طالب واحد فقط
        self.assertEqual(ctx['sabr_stats']['done'], 1)
        self.assertEqual(ctx['sabr_stats']['count'], 1)         # سبر المفصول غير محتسَب

    def test_stats_assistant_excludes_not_enrolled(self):
        out = ai_query.run_spec({
            'subject': 'students', 'date_from': None, 'date_to': None, 'age_min': None, 'age_max': None,
            'circles': [], 'name_contains': '', 'metrics': ['present', 'absent'], 'conditions': [],
            'sort_by': 'present', 'sort_dir': 'desc', 'group_by': 'person',
            'monthly_columns': False, 'title': '', 'limit': 100,
        })
        names = [r[0] for r in out['rows']]
        self.assertEqual(names, ['حاضر_داخل'])

    def test_home_and_recitation_exclude_not_enrolled(self):
        for path, label in (('/home/', 'الرئيسية'), ('/recitation/', 'الدورات القرآنية')):
            self._assert_clean(self.client.get(path).content.decode(), label)

    # ── الحماية من التسجيل ──
    def test_cannot_record_attendance_for_withdrawn_student(self):
        resp = self.client.post(f'/circles/{self.circle.id}/attendance/save/',
                                {'entity_type': 'student', 'entity_id': str(self.gone.id),
                                 'status': 'present'})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Attendance.objects.filter(student=self.gone,
                                                   date=self.today).exclude(
            date__in=self.days).exists())

    def test_withdrawing_removes_from_stats_immediately(self):
        from django.http import HttpRequest
        before = views._stats_context(HttpRequest(), paginate=False)['students_stats']['people']
        self.assertEqual({p['name'] for p in before}, {'حاضر_داخل'})
        self.inside.withdraw()
        cache_utils.invalidate_stats()
        after = views._stats_context(HttpRequest(), paginate=False)['students_stats']['people']
        self.assertEqual(after, [])

class WhatsAppWakeTests(SimpleTestCase):
    @override_settings(WAHA_RENDER_URL='https://waha.example', WAHA_API_KEY='test-key')
    @mock.patch('halaqat.whatsapp_utils.requests.get')
    def test_wake_is_a_read_only_sessions_request(self, get):
        from halaqat.whatsapp_utils import wake_whatsapp_service
        get.return_value.ok = True
        self.assertTrue(wake_whatsapp_service())
        self.assertEqual(get.call_args.args[0], 'https://waha.example/api/sessions')
        self.assertEqual(get.call_args.kwargs['headers']['X-Api-Key'], 'test-key')

    @mock.patch('halaqat.views.connections')
    @mock.patch('halaqat.views._send_whatsapp_absent_messages')
    @mock.patch('halaqat.views.time.sleep')
    @mock.patch('halaqat.views.time.monotonic', side_effect=[10, 25])
    @mock.patch('halaqat.views.wake_whatsapp_service', return_value=True)
    def test_worker_waits_from_wake_request_before_sending(self, wake, clock, sleep, send, connections):
        views._WHATSAPP_SEND_LOCK.acquire()
        views._queue_whatsapp_absent_messages(timezone.localdate(), None, 'x', [1], {'1': {}})
        sleep.assert_called_once_with(45)
        send.assert_called_once()
        self.assertLess(sleep.call_count, 2)
        self.assertTrue(views._WHATSAPP_SEND_LOCK.acquire(blocking=False))
        views._WHATSAPP_SEND_LOCK.release()
