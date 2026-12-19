"""المساعد الإحصائي: فلاتر الحقول (ai_fields)، التجميع بالأستاذ، البرومت المولَّد، ورابط الـ API الواحد."""
import datetime

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from . import ai_fields, ai_query, cache_utils
from .ai_config import parse_ai_url
from .models import Attendance, Circle, Student, Teacher


def spec_for(raw, subject='students'):
    today = timezone.localdate()
    circles = [{'id': c.id, 'name': c.name} for c in Circle.objects.all()]
    spec, warns = ai_query.validate_spec(dict({'subject': subject, 'group_by': 'person',
                                               'metrics': ['present', 'absent']}, **raw), circles, today)
    return spec, warns


class FilterTests(TestCase):
    def setUp(self):
        cache_utils.invalidate_all()
        y = timezone.localdate().year
        self.t1 = Teacher.objects.create(name='الشيخ أحمد', phone='0500000001')
        self.t2 = Teacher.objects.create(name='الشيخ خالد')
        self.c1 = Circle.objects.create(name='حلقة النور', teacher=self.t1, whatsapp_group_invite='https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQrStUv')
        self.c2 = Circle.objects.create(name='حلقة الهدى', teacher=self.t2)
        self.a = Student.objects.create(name='أنس', circle=self.c1, phone='0555', birth_date=datetime.date(y - 10, 1, 1), notes='يحتاج متابعة')
        self.b = Student.objects.create(name='بلال', circle=self.c1, birth_date=datetime.date(y - 15, 1, 1))
        self.c = Student.objects.create(name='جابر', circle=self.c2, phone='0556', birth_date=datetime.date(y - 13, 1, 1))
        today = timezone.localdate()
        for s in (self.a, self.b, self.c):
            Attendance.objects.create(student=s, date=today, status='present')

    def names(self, raw, subject='students'):
        spec, _ = spec_for(raw, subject)
        res = ai_query.run_spec(spec)
        return sorted(r[0] for r in res['rows'])

    def test_numeric_filter_on_age(self):
        self.assertEqual(self.names({'filters': [{'field': 'age', 'op': 'gt', 'value': '12'}]}), ['بلال', 'جابر'])

    def test_boolean_filter_phone_presence(self):
        self.assertEqual(self.names({'filters': [{'field': 'has_phone', 'op': 'is_false'}]}), ['بلال'])

    def test_filters_are_combined_with_and(self):
        raw = {'filters': [{'field': 'age', 'op': 'gte', 'value': '13'}, {'field': 'has_phone', 'op': 'is_true'}]}
        self.assertEqual(self.names(raw), ['جابر'])

    def test_teacher_and_circle_text_filters_ignore_arabic_variants(self):
        self.assertEqual(self.names({'filters': [{'field': 'teacher_name', 'op': 'contains', 'value': 'احمد'}]}),
                         ['أنس', 'بلال'])
        self.assertEqual(self.names({'filters': [{'field': 'circle_name', 'op': 'contains', 'value': 'الهدي'}]}), ['جابر'])

    def test_circle_attribute_filter(self):
        self.assertEqual(self.names({'filters': [{'field': 'circle_has_whatsapp', 'op': 'is_true'}]}), ['أنس', 'بلال'])

    def test_auto_discovered_student_field_notes(self):
        self.assertEqual(self.names({'filters': [{'field': 'notes', 'op': 'contains', 'value': 'متابعة'}]}), ['أنس'])
        self.assertEqual(self.names({'filters': [{'field': 'notes', 'op': 'empty'}]}), ['بلال', 'جابر'])

    def test_status_filters(self):
        self.assertEqual(self.names({'filters': [{'field': 'is_withdrawn', 'op': 'is_true'}]}), [])

    def test_group_by_teacher(self):
        spec, _ = spec_for({'group_by': 'teacher', 'metrics': ['people', 'present']})
        rows = {r[0]: r for r in ai_query.run_spec(spec)['rows']}
        self.assertEqual(set(rows), {'الشيخ أحمد', 'الشيخ خالد'})
        self.assertEqual(rows['الشيخ أحمد'][1], 2)

    def test_teacher_subject_filters(self):
        from .models import TeacherAttendance
        for t, c in ((self.t1, self.c1), (self.t2, self.c2)):
            TeacherAttendance.objects.create(teacher=t, circle=c, date=timezone.localdate(), status='present')
        self.assertEqual(self.names({'filters': [{'field': 'has_phone', 'op': 'is_true'}]}, 'teachers'), ['الشيخ أحمد'])
        self.assertEqual(self.names({'filters': [{'field': 'student_count', 'op': 'gte', 'value': '2'}]}, 'teachers'),
                         ['الشيخ أحمد'])

    def test_few_queries_regardless_of_student_count(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for i in range(60):
            s = Student.objects.create(name=f'ط{i}', circle=self.c1)
            Attendance.objects.create(student=s, date=timezone.localdate(), status='present')
        cache_utils.invalidate_all()
        spec, _ = spec_for({'filters': [{'field': 'teacher_name', 'op': 'contains', 'value': 'احمد'},
                                        {'field': 'age', 'op': 'empty'}]})
        ai_query.run_spec(spec)                      # يسخّن الكاش
        with CaptureQueriesContext(connection) as q:
            ai_query.run_spec(spec)
        self.assertLess(len(q), 12)


class ValidationTests(TestCase):
    def test_bad_filters_are_dropped_with_warnings(self):
        raw = [{'field': 'password', 'op': 'eq', 'value': 'x'},
               {'field': 'age', 'op': 'contains', 'value': 'x'},
               {'field': 'age', 'op': 'gt', 'value': 'abc'},
               {'field': 'joined_at', 'op': 'lt', 'value': 'غداً'},
               {'field': 'age', 'op': 'gt', 'value': '9'},
               'junk', None]
        out, warns = ai_fields.validate_filters(raw, 'students')
        self.assertEqual(out, [{'field': 'age', 'op': 'gt', 'value': 9}])
        self.assertGreaterEqual(len(warns), 4)

    def test_filter_count_is_capped(self):
        raw = [{'field': 'age', 'op': 'gt', 'value': str(i)} for i in range(20)]
        out, warns = ai_fields.validate_filters(raw, 'students')
        self.assertEqual(len(out), ai_fields.MAX_FILTERS)

    def test_phone_numbers_are_never_filterable_by_content(self):
        keys = {f.key for f in ai_fields.registry('students')}
        self.assertTrue({'has_phone', 'has_extra_phone'} <= keys)
        self.assertFalse(keys & {'phone', 'phone_alt1', 'phone_alt2', 'whatsapp_group_invite', 'circle_whatsapp_group_invite'})

    def test_new_model_fields_appear_automatically(self):
        keys = {f.key for f in ai_fields.registry('students')}
        self.assertTrue({'notes', 'withdrawn_reason', 'circle_description'} <= keys)

    def test_choice_filter_requires_known_value(self):
        from . import ai_fields as af
        f = af.Field('level', 'المستوى', 'choice', 'students', choices=[('a', 'أ'), ('b', 'ب')])
        orig = af.registry
        af.registry = lambda subject: orig(subject) + ([f] if subject == 'students' else [])
        try:
            ok, _ = af.validate_filters([{'field': 'level', 'op': 'eq', 'value': 'a'}], 'students')
            bad, w = af.validate_filters([{'field': 'level', 'op': 'eq', 'value': 'zzz'}], 'students')
        finally:
            af.registry = orig
        self.assertEqual((len(ok), len(bad)), (1, 0))

    def test_tool_schema_lists_every_registry_field(self):
        enum = ai_query.build_tool_schema()['input_schema']['properties']['filters']['items']['properties']['field']['enum']
        self.assertEqual(set(enum), set(ai_fields.field_keys()))


class PromptTests(SimpleTestCase):
    def render(self, template):
        return ai_query._render_prompt(template, datetime.date(2026, 12, 18), ['حلقة النور'])

    def test_default_prompt_contains_field_catalog(self):
        text = self.render(ai_query.DEFAULT_SYSTEM_PROMPT)
        self.assertIn('has_phone', text)
        self.assertIn('teacher_name', text)
        self.assertEqual(text.count(ai_query.FIELDS_MARK), 1 + text.count('(استعملها في filters)'))

    def test_custom_prompt_without_slot_gets_catalog_once(self):
        once = self.render('برومت مخصّص قصير {today}')
        self.assertIn('has_phone', once)
        twice = self.render(once)                       # يُعبَّأ مرتين (prompt_for ثم build_request_body)
        self.assertEqual(once, twice)

    def test_stock_prompt_detection(self):
        self.assertTrue(ai_query.is_stock_prompt(''))
        self.assertTrue(ai_query.is_stock_prompt(ai_query.DEFAULT_SYSTEM_PROMPT))
        self.assertFalse(ai_query.is_stock_prompt('برومتي الخاص'))
        self.assertEqual(len(ai_query.LEGACY_PROMPT_SHA1), 1)


class UrlParsingTests(SimpleTestCase):
    def test_full_gemini_url_with_key(self):
        u = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent?key=AIza123'
        self.assertEqual(parse_ai_url(u), ('https://generativelanguage.googleapis.com/v1beta', 'gemini-flash-latest', 'AIza123'))

    def test_base_url_only_and_other_providers(self):
        self.assertEqual(parse_ai_url('https://generativelanguage.googleapis.com/v1beta?key=K'),
                         ('https://generativelanguage.googleapis.com/v1beta', '', 'K'))
        self.assertEqual(parse_ai_url('https://api.groq.com/openai/v1/chat/completions')[0], 'https://api.groq.com/openai/v1')
        self.assertEqual(parse_ai_url('https://api.anthropic.com/v1/messages')[0], 'https://api.anthropic.com/v1')
        self.assertEqual(parse_ai_url(''), ('', '', ''))
        self.assertEqual(parse_ai_url('not a url at all')[2], '')


class AssistantEndToEndTests(TestCase):
    """السؤال بالعربية ⇒ (Gemini مُحاكى) ⇒ مواصفة بفلاتر ⇒ جدول، عبر الواجهة الحقيقية."""

    def setUp(self):
        from unittest import mock
        from django.contrib.auth.models import User
        cache_utils.invalidate_all()
        y = timezone.localdate().year
        c = Circle.objects.create(name='حلقة النور', teacher=Teacher.objects.create(name='الشيخ أحمد'))
        for name, age, phone in (('أنس', 10, '055'), ('بلال', 15, ''), ('جابر', 13, '056')):
            s = Student.objects.create(name=name, circle=c, phone=phone, birth_date=datetime.date(y - age, 1, 1))
            Attendance.objects.create(student=s, date=timezone.localdate(), status='present')
        self.client.force_login(User.objects.create_superuser('adm', 'a@a.a', 'pw'))
        self.mock = mock

    def test_question_with_filters_end_to_end(self):
        from django.test import override_settings
        from .tests_fixes import _FakeResponse
        args = {'subject': 'students', 'group_by': 'person', 'metrics': ['present'],
                'filters': [{'field': 'age', 'op': 'gt', 'value': '12'}, {'field': 'has_phone', 'op': 'is_true'}]}
        fake = _FakeResponse(200, {'candidates': [{'content': {'parts': [
            {'functionCall': {'name': ai_query.TOOL_NAME, 'args': args}}]}}]})
        with override_settings(AI_API_KEY='KEY', AI_BASE_URL='https://generativelanguage.googleapis.com/v1beta',
                               AI_MODEL='gemini-flash-latest'):
            with self.mock.patch('requests.post', return_value=fake) as post:
                r = self.client.post('/stats/assistant/ask/', {'question': 'الطلاب فوق 12 سنة ولهم رقم هاتف'})
        data = r.json()
        self.assertTrue(data['ok'], data)
        self.assertEqual([row[0] for row in data['result']['rows']], ['جابر'])
        self.assertIn('العمر (بالسنوات) أكبر من 12', str(data['result']))   # يظهر في «فهمتُ سؤالك كالتالي»
        sent = post.call_args.kwargs['json']
        prompt = sent['systemInstruction']['parts'][0]['text'] if 'systemInstruction' in sent else str(sent)
        self.assertIn('has_phone', prompt)                       # فهرس الحقول وصل للنموذج
        decl = sent['tools'][0]['functionDeclarations'][0]['parameters']['properties']['filters']
        self.assertIn('age', decl['items']['properties']['field']['enum'])

    def test_manual_run_with_filters_and_export(self):
        import json
        spec = {'subject': 'students', 'group_by': 'teacher', 'metrics': ['people', 'present'],
                'filters': [{'field': 'has_phone', 'op': 'is_false'}]}
        r = self.client.post('/stats/assistant/run/', {'spec': json.dumps(spec)})
        data = r.json()
        self.assertTrue(data['ok'], data)
        self.assertEqual([(row[0], row[1]) for row in data['result']['rows']], [('الشيخ أحمد', 1)])
        x = self.client.post('/stats/assistant/export/xlsx/', {'spec': json.dumps(spec)})
        self.assertEqual(x.status_code, 200)
