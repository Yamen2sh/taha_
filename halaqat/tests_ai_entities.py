"""
المساعد الإحصائي الموسَّع: الفترات المسمّاة، سجلّ الكيانات، المحرّك العام للاستعلامات،
وأنواع الجواب (جدول/رقم/رسم/نص/توضيح/تصحيح/شرح) مع خصوصية الأسماء.
"""
import datetime
import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from . import ai_entities, ai_fields, ai_periods, ai_query, cache_utils, views
from .models import (AssistantQuery, Attendance, Circle, Course, CourseAttendance, Recitation, Student, Teacher,
                     TeacherAttendance)
from .tests_fixes import _FakeResponse

TODAY = datetime.date(2026, 3, 20)          # جمعة
STATUS = dict(Attendance.STATUS_CHOICES)


# ───────────────────────── الفترات ─────────────────────────

class PeriodTests(SimpleTestCase):
    def test_named_periods_are_resolved_by_the_server(self):
        r = ai_periods.resolve_period
        self.assertEqual(r('this_month', TODAY), (datetime.date(2026, 3, 1), TODAY))
        self.assertEqual(r('last_month', TODAY), (datetime.date(2026, 2, 1), datetime.date(2026, 2, 28)))
        self.assertEqual(r('this_year', TODAY), (datetime.date(2026, 1, 1), TODAY))
        self.assertEqual(r('last_year', TODAY), (datetime.date(2025, 1, 1), datetime.date(2025, 12, 31)))
        self.assertEqual(r('yesterday', TODAY), (datetime.date(2026, 3, 19),) * 2)
        self.assertEqual(r('last_7_days', TODAY), (datetime.date(2026, 3, 14), TODAY))
        self.assertIsNone(r('all', TODAY))
        self.assertIsNone(r('nonsense', TODAY))

    def test_week_starts_on_saturday(self):
        # الجمعة 20 آذار ⇒ الأسبوع بدأ السبت 14 آذار؛ والماضي من السبت 7 إلى الجمعة 13
        self.assertEqual(ai_periods.resolve_period('this_week', TODAY), (datetime.date(2026, 3, 14), TODAY))
        self.assertEqual(ai_periods.resolve_period('last_week', TODAY),
                         (datetime.date(2026, 3, 7), datetime.date(2026, 3, 13)))

    def test_month_arithmetic_crosses_years_and_short_months(self):
        self.assertEqual(ai_periods.resolve_period('last_month', datetime.date(2026, 1, 15)),
                         (datetime.date(2025, 12, 1), datetime.date(2025, 12, 31)))
        start, end = ai_periods.resolve_period('last_3_months', datetime.date(2026, 5, 31))
        self.assertEqual((start, end), (datetime.date(2026, 3, 1), datetime.date(2026, 5, 31)))

    def test_end_never_passes_today(self):
        for key in ai_periods.PERIODS:
            rng = ai_periods.resolve_period(key, TODAY)
            if rng:
                self.assertLessEqual(rng[1], TODAY, key)

    def test_stats_spec_accepts_a_period_key_and_a_view(self):
        spec, _ = ai_query.validate_spec({'subject': 'students', 'group_by': 'circle', 'metrics': ['rate'],
                                          'period': 'last_month', 'view': 'bar'}, [], TODAY)
        self.assertEqual((spec['date_from'], spec['date_to'], spec['view']), ('2026-02-01', '2026-02-28', 'bar'))
        spec, _ = ai_query.validate_spec({'subject': 'students', 'group_by': 'circle', 'metrics': ['rate'],
                                          'period': 'last_month', 'date_from': '2026-03-05', 'view': 'pie3d'}, [], TODAY)
        self.assertEqual((spec['date_from'], spec['view']), ('2026-03-05', 'table'))     # التاريخ الصريح يغلب


# ───────────────────────── دوال مساعدة نقية ─────────────────────────

class AssistantHelperTests(SimpleTestCase):
    def test_classify_response_kinds(self):
        c = ai_query.classify
        self.assertEqual(c({'unsupported': True, 'mode': 'query'}), 'unsupported')
        self.assertEqual(c({'mode': 'clarify', 'clarify_question': 'x'}), 'clarify')
        self.assertEqual(c({'mode': 'text', 'text': 'x'}), 'text')
        self.assertEqual(c({'mode': 'query', 'query': {}}), 'query')
        self.assertEqual(c({'entity': 'attendance'}), 'query')                 # مواصفة منظَّفة محفوظة في السجلّ
        self.assertEqual(c({'subject': 'students', 'metrics': ['rate']}), 'stats')   # الصيغة القديمة بلا mode
        self.assertEqual(c('junk'), 'stats')

    def test_repair_question_carries_the_errors_and_previous_attempt(self):
        text = ai_query.repair_question('سؤالي', {'mode': 'query'}, ['حقل س غير موجود'])
        self.assertIn('سؤالي', text)
        self.assertIn('حقل س غير موجود', text)
        self.assertIn('[تصحيح]', text)

    def _result(self):
        return {'title': 'الغياب', 'understood': 'x', 'row_count': 3, 'notes': [], 'aggregated': True,
                'columns': [{'label': 'اسم الطالب', 'kind': 'text', 'pii': 'student', 'free': False},
                            {'label': 'اسم الأستاذ', 'kind': 'text', 'pii': 'teacher', 'free': False},
                            {'label': 'العدد', 'kind': 'int', 'pii': '', 'free': False}],
                'rows': [['أحمد علي', 'الشيخ سعيد', 5], ['سارة', 'الشيخ سعيد', 3], ['أحمد علي', 'الشيخ خالد', 1]],
                'summary': ['الإجمالي', None, 9]}

    def test_names_are_pseudonymised_before_leaving_the_system(self):
        text, reverse = ai_query.narration_payload('من الأكثر غياباً؟', self._result())
        for real in ('أحمد', 'سارة', 'سعيد', 'خالد'):
            self.assertNotIn(real, text)
        self.assertIn('طالب 1', text)
        self.assertEqual(reverse['طالب 1'], 'أحمد علي')
        self.assertEqual(reverse['أستاذ 2'], 'الشيخ خالد')

    def test_aliases_are_restored_with_arabic_prefixes(self):
        _text, reverse = ai_query.narration_payload('س', self._result())
        out = ai_query.restore_aliases('الطالب 1 غاب، وللطالب 2 ثلاث، وطالب 12 يبقى، وطالب 1.', reverse)
        self.assertEqual(out, 'الطالب أحمد علي غاب، وللطالب سارة ثلاث، وطالب 12 يبقى، وأحمد علي.')

    def test_only_aggregated_results_without_free_text_are_narrated(self):
        base = self._result()
        self.assertTrue(ai_query.can_narrate(base))
        self.assertFalse(ai_query.can_narrate({**base, 'aggregated': False}))            # قوائم خام
        self.assertFalse(ai_query.can_narrate({**base, 'rows': []}))
        free = [dict(base['columns'][0], free=True)] + base['columns'][1:]
        self.assertFalse(ai_query.can_narrate({**base, 'columns': free}))                # أسباب فصل/أوصاف

    def test_request_bodies_can_target_another_tool(self):
        for kind in ('anthropic', 'gemini', 'openai'):
            body = json.dumps(ai_query.build_request_body('س', TODAY, [], 'm', kind=kind,
                                                          schema=ai_query.narrate_schema(), system='SYS'))
            self.assertIn(ai_query.NARRATE_TOOL, body)
            self.assertNotIn(ai_query.TOOL_NAME, body)
            self.assertIn('SYS', body)


# ───────────────────────── سجلّ الكيانات والمحرّك ─────────────────────────

class RegistryTests(TestCase):
    def test_every_entity_is_well_formed(self):
        for ent in ai_entities.entities().values():
            keys = [f.key for f in ent.fields]
            self.assertEqual(len(keys), len(set(keys)), ent.key)
            self.assertTrue(ent.columns and set(ent.columns) <= set(keys), ent.key)
            self.assertTrue(not ent.date_field or ent.date_field in keys, ent.key)

    def test_phones_notes_and_links_are_never_queryable(self):
        forbidden = {'phone', 'phone_alt1', 'phone_alt2', 'notes', 'whatsapp_group_invite', 'partner_name'}
        for ent in ai_entities.entities().values():
            self.assertFalse({f.key for f in ent.fields} & forbidden, ent.key)

    def test_catalogs_are_generated_and_serialisable(self):
        text = ai_entities.catalog_text()
        for key in ai_entities.entity_keys():
            self.assertIn(key, text)
        catalog = ai_entities.ui_catalog()
        json.dumps(catalog, ensure_ascii=False)
        self.assertEqual({e['key'] for e in catalog['entities']}, set(ai_entities.entity_keys()))

    def test_tool_schema_and_prompt_follow_the_registry(self):
        schema = ai_query.build_tool_schema()['input_schema']
        props = schema['properties']
        self.assertEqual(schema['required'], ['mode'])
        self.assertEqual(props['mode']['enum'], list(ai_query.MODES))
        self.assertEqual(props['query']['properties']['entity']['enum'], ai_entities.entity_keys())
        self.assertEqual(props['period']['enum'], list(ai_periods.PERIODS))
        prompt = ai_query._render_prompt(ai_query.DEFAULT_SYSTEM_PROMPT, TODAY, ['حلقة النور'])
        for needle in ('course_attendance', 'student_state', 'حلقة النور', 'mode=query'):
            self.assertIn(needle, prompt)
        once = ai_query._render_prompt('برومت مخصّص قصير {today}', TODAY, [])
        self.assertIn('course_attendance', once)
        self.assertEqual(once, ai_query._render_prompt(once, TODAY, []))               # لا يتكرر الفهرس


class QueryEngineTests(TestCase):
    def setUp(self):
        cache_utils.invalidate_all()
        self.today = TODAY
        t1, t2 = Teacher.objects.create(name='الشيخ أحمد'), Teacher.objects.create(name='الشيخ خالد')
        self.t1, self.t2 = t1, t2
        self.c1 = Circle.objects.create(name='حلقة النور', teacher=t1)
        self.c2 = Circle.objects.create(name='حلقة الهدى', teacher=t2)
        born = lambda age: datetime.date(2026 - age, 1, 1)                                       # noqa: E731
        self.a = Student.objects.create(name='أنس', circle=self.c1, phone='055', birth_date=born(10))
        self.b = Student.objects.create(name='بلال', circle=self.c1, birth_date=born(15))
        self.c = Student.objects.create(name='جابر', circle=self.c2, phone='056', birth_date=born(13))
        self.gone = Student.objects.create(name='خالد', circle=self.c2, birth_date=born(12))
        self.gone.withdraw('سفر')
        d = datetime.date
        for student, day, status in ((self.a, d(2026, 3, 2), 'absent'), (self.a, d(2026, 3, 3), 'absent'),
                                     (self.a, d(2026, 3, 9), 'present'), (self.b, d(2026, 3, 2), 'absent'),
                                     (self.b, d(2026, 3, 9), 'late'), (self.c, d(2026, 3, 2), 'present'),
                                     (self.gone, d(2026, 3, 2), 'absent')):
            Attendance.objects.create(student=student, date=day, status=status)

    def run_q(self, raw, today=None):
        today = today or self.today
        clean, warns, errors = ai_entities.validate_query(raw, today)
        self.assertEqual(errors, [], errors)
        return ai_entities.run_query(clean, today), clean, warns

    @staticmethod
    def as_dict(result):
        return {row[0]: row[1] for row in result['rows']}

    def test_count_by_status_has_totals_and_skips_withdrawn_students(self):
        res, _c, _w = self.run_q({'entity': 'attendance', 'group_by': [{'field': 'status'}],
                                  'aggregations': [{'fn': 'count'}], 'view': 'pie'})
        self.assertEqual(self.as_dict(res), {STATUS['absent']: 3, STATUS['present']: 2, STATUS['late']: 1})
        self.assertEqual(res['summary'][-1], 6)
        self.assertEqual((res['view'], res['mode'], res['aggregated']), ('pie', 'query', True))

    def test_absences_by_weekday(self):
        res, _c, _w = self.run_q({'entity': 'attendance', 'filters': [{'field': 'status', 'op': 'eq', 'value': 'غائب'}],
                                  'group_by': [{'field': 'date', 'bucket': 'weekday'}],
                                  'aggregations': [{'fn': 'count'}]})
        self.assertEqual(res['rows'], [['الاثنين', 2], ['الثلاثاء', 1]])

    def test_distinct_students_as_a_single_number(self):
        res, clean, _w = self.run_q({'entity': 'attendance', 'view': 'number', 'date_from': '2026-03-01',
                                     'date_to': '2026-03-20', 'filters': [{'field': 'status', 'op': 'eq', 'value': 'absent'}],
                                     'aggregations': [{'fn': 'count_distinct', 'field': 'student_name', 'label': 'عدد الطلاب'}]})
        self.assertEqual((res['rows'], clean['view']), ([[2]], 'number'))
        self.assertEqual(res['columns'][0]['label'], 'عدد الطلاب')

    def test_having_filters_grouped_results(self):
        res, _c, _w = self.run_q({'entity': 'attendance', 'filters': [{'field': 'status', 'op': 'eq', 'value': 'absent'}],
                                  'group_by': ['student_name'], 'aggregations': [{'fn': 'count', 'label': 'غيابات'}],
                                  'having': [{'target': 'غيابات', 'op': '>=', 'value': 2}]})
        self.assertEqual(res['rows'], [['أنس', 2]])
        self.assertIsNone(res['summary'])                                           # بعد having لا إجمالي مضلِّل

    def test_default_scope_is_active_students_and_state_filter_overrides_it(self):
        res, _c, _w = self.run_q({'entity': 'students', 'aggregations': [{'fn': 'count'}]})
        self.assertEqual(res['rows'], [[3]])
        res, _c, _w = self.run_q({'entity': 'students', 'filters': [{'field': 'student_state', 'op': 'eq', 'value': 'withdrawn'}],
                                  'columns': ['student_name', 'withdrawn_reason']})
        self.assertEqual(res['rows'], [['خالد', 'سفر']])
        res, _c, _w = self.run_q({'entity': 'attendance', 'filters': [{'field': 'student_state', 'op': 'eq', 'value': 'مفصول'}],
                                  'aggregations': [{'fn': 'count'}]})
        self.assertEqual(res['rows'], [[1]])

    def test_students_per_circle_sorted_by_count(self):
        res, _c, _w = self.run_q({'entity': 'students', 'group_by': [{'field': 'circle_name'}],
                                  'aggregations': [{'fn': 'count', 'label': 'عدد الطلاب'}]})
        self.assertEqual(res['rows'], [['حلقة النور', 2], ['حلقة الهدى', 1]])

    def test_age_is_computed_and_filterable(self):
        res, _c, _w = self.run_q({'entity': 'students', 'aggregations': [{'fn': 'avg', 'field': 'student_age'}]})
        self.assertEqual(res['rows'], [[12.7]])
        self.assertEqual(res['columns'][0]['kind'], 'num')
        res, _c, _w = self.run_q({'entity': 'students', 'columns': ['student_name'],
                                  'filters': [{'field': 'student_age', 'op': 'gt', 'value': '12'}]})
        self.assertEqual(res['rows'], [['بلال'], ['جابر']])

    def test_boolean_phone_presence(self):
        res, _c, _w = self.run_q({'entity': 'students', 'columns': ['student_name'],
                                  'filters': [{'field': 'has_phone', 'op': 'is_false'}]})
        self.assertEqual(res['rows'], [['بلال']])

    def test_recitation_grades_and_pages(self):
        d = datetime.date
        Recitation.objects.create(student=self.a, date=d(2026, 3, 2), grade='excellent', from_page=1, to_page=3)
        Recitation.objects.create(student=self.b, date=d(2026, 3, 2), grade='good', from_page=5, to_page=5)
        Recitation.objects.create(student=self.a, date=d(2026, 3, 3), grade='excellent', from_page=10, to_page=10)
        Recitation.objects.create(student=self.c, date=d(2026, 3, 3), grade='', from_page=7, to_page=7)
        Recitation.objects.create(student=self.c, date=d(2026, 3, 2), grade='excellent', from_page=1, to_page=2,
                                  partner_role='listener')                                  # «المُسرَد له» لا يُحسب
        res, _c, _w = self.run_q({'entity': 'recitations', 'group_by': [{'field': 'grade'}],
                                  'aggregations': [{'fn': 'count'}]})
        grades = dict(Recitation.GRADE_CHOICES)
        self.assertEqual(self.as_dict(res), {grades['excellent']: 2, grades['good']: 1, 'غير محدد': 1})
        res, _c, _w = self.run_q({'entity': 'recitations', 'aggregations': [{'fn': 'sum', 'field': 'pages', 'label': 'الصفحات'}]})
        self.assertEqual(res['rows'], [[6]])

    def test_time_series_labels(self):
        res, _c, _w = self.run_q({'entity': 'attendance', 'group_by': [{'field': 'date', 'bucket': 'month'}],
                                  'aggregations': [{'fn': 'count'}], 'view': 'line'})
        self.assertEqual((res['rows'], res['view']), ([['2026-03', 6]], 'line'))
        Student.objects.filter(pk=self.a.pk).update(
            joined_at=timezone.make_aware(datetime.datetime(2025, 12, 15, 10, 0)))
        res, _c, _w = self.run_q({'entity': 'students', 'group_by': [{'field': 'joined_at', 'bucket': 'month'}],
                                  'aggregations': [{'fn': 'count'}]})
        self.assertEqual(self.as_dict(res)['2025-12'], 1)

    def test_courses_and_teachers_entities(self):
        course = Course.objects.create(name='تجويد')
        course.students.add(self.a, self.b, self.gone)
        CourseAttendance.objects.create(course=course, student=self.a, date=datetime.date(2026, 3, 2), status='present')
        res, _c, _w = self.run_q({'entity': 'course_students', 'group_by': ['course_name'], 'aggregations': ['count']})
        self.assertEqual(res['rows'], [['تجويد', 2]])
        res, _c, _w = self.run_q({'entity': 'course_attendance', 'group_by': ['status'], 'aggregations': ['count']})
        self.assertEqual(res['rows'], [[STATUS['present'], 1]])
        for i, status in enumerate(('present', 'present', 'absent')):
            TeacherAttendance.objects.create(teacher=self.t1, circle=self.c1, status=status,
                                             date=datetime.date(2026, 3, 2) + datetime.timedelta(days=i))
        res, _c, _w = self.run_q({'entity': 'teacher_attendance', 'group_by': ['status'], 'aggregations': ['count']})
        self.assertEqual(sum(r[1] for r in res['rows']), 3)
        res, _c, _w = self.run_q({'entity': 'teachers', 'aggregations': ['count']})
        self.assertEqual(res['rows'], [[2]])

    def test_period_presets_use_the_given_today(self):
        raw = {'entity': 'attendance', 'aggregations': ['count']}
        self.assertEqual(self.run_q(dict(raw, period='this_month'))[0]['rows'], [[6]])
        self.assertEqual(self.run_q(dict(raw, period='last_month'))[0]['rows'], [[0]])
        res, clean, _w = self.run_q(dict(raw, period='this_month'))
        self.assertEqual((clean['date_from'], clean['date_to'], res['period']),
                         ('2026-03-01', '2026-03-20', ['2026-03-01', '2026-03-20']))
        self.assertEqual(self.run_q({'entity': 'attendance', 'aggregations': ['count'],
                                     'filters': [{'field': 'date', 'op': 'in_period', 'value': 'last_month'}]})[0]['rows'], [[0]])

    def test_plain_list_with_columns_sort_and_limit(self):
        res, _c, _w = self.run_q({'entity': 'attendance', 'columns': ['date', 'student_name', 'status'],
                                  'sort': [{'by': 'date', 'dir': 'asc'}], 'limit': 3})
        self.assertEqual((res['row_count'], len(res['rows']), res['truncated']), (6, 3, True))
        self.assertEqual(res['rows'][0], ['2026-03-02', 'أنس', STATUS['absent']])
        self.assertFalse(res['aggregated'])
        self.assertTrue(any('المعروض' in n for n in res['notes']))

    def test_free_text_columns_are_flagged_and_block_narration(self):
        res, _c, _w = self.run_q({'entity': 'students', 'filters': [{'field': 'student_state', 'op': 'eq', 'value': 'withdrawn'}],
                                  'group_by': ['withdrawn_reason'], 'aggregations': ['count']})
        self.assertTrue(res['columns'][0]['free'])
        self.assertFalse(ai_query.can_narrate(res))

    def test_user_text_is_only_ever_a_bound_parameter(self):
        res, _c, _w = self.run_q({'entity': 'students', 'columns': ['student_name'],
                                  'filters': [{'field': 'student_name', 'op': 'contains', 'value': "'; DROP TABLE halaqat_student; --"}]})
        self.assertEqual(res['rows'], [])
        self.assertEqual(Student.objects.count(), 4)

    def test_clean_spec_round_trips_through_history_json(self):
        _res, clean, _w = self.run_q({'entity': 'attendance', 'group_by': [{'field': 'date', 'bucket': 'month'}, 'status'],
                                      'aggregations': [{'fn': 'count'}], 'having': [{'target': 'العدد', 'op': '>', 'value': 0}],
                                      'period': 'this_month', 'view': 'table'})
        stored = json.loads(ai_query.spec_to_json(clean))
        again, warns, errors = ai_entities.validate_query(stored, self.today)
        self.assertEqual((again, warns, errors), (clean, [], []))

    def test_errors_are_specific_enough_for_the_model_to_repair(self):
        _c, _w, errors = ai_entities.validate_query(
            {'entity': 'attendance', 'filters': [{'field': 'nope', 'op': 'eq', 'value': '1'},
                                                 {'field': 'status', 'op': 'gt', 'value': 'x'},
                                                 {'field': 'student_age', 'op': 'gt', 'value': 'abc'}],
             'aggregations': [{'fn': 'sum', 'field': 'status'}, {'fn': 'median', 'field': 'date'}]}, self.today)
        self.assertEqual(len(errors), 5)
        self.assertIn('student_name', errors[0])                                    # يذكر الحقول المتاحة
        self.assertEqual(ai_entities.validate_query({'entity': 'weird'}, self.today)[0], None)


# ───────────────────────── أنواع الجواب عبر الواجهة الحقيقية ─────────────────────────

def _gemini(args, name=ai_query.TOOL_NAME):
    return _FakeResponse(200, {'candidates': [{'content': {'parts': [{'functionCall': {'name': name, 'args': args}}]}}]})


AI_SETTINGS = dict(AI_API_KEY='KEY', AI_BASE_URL='https://generativelanguage.googleapis.com/v1beta',
                   AI_MODEL='gemini-flash-latest', ASSISTANT_RATE_LIMIT_PER_HOUR=1000)


@override_settings(**AI_SETTINGS)
class AssistantModesTests(TestCase):
    def setUp(self):
        cache_utils.invalidate_all()
        c1 = Circle.objects.create(name='حلقة النور', teacher=Teacher.objects.create(name='الشيخ أحمد'))
        c2 = Circle.objects.create(name='حلقة الهدى', teacher=Teacher.objects.create(name='الشيخ خالد'))
        self.a = Student.objects.create(name='أنس', circle=c1)
        self.b = Student.objects.create(name='بلال', circle=c1)
        Student.objects.create(name='جابر', circle=c2)
        today = timezone.localdate()
        Attendance.objects.create(student=self.a, date=today, status='absent')
        Attendance.objects.create(student=self.a, date=today - datetime.timedelta(days=1), status='absent')
        Attendance.objects.create(student=self.b, date=today, status='absent')
        self.client.force_login(User.objects.create_superuser('adm', 'a@a.a', 'pw'))

    def ask(self, *responses, question='سؤال تجريبي'):
        with mock.patch('requests.post', side_effect=list(responses)) as post:
            r = self.client.post('/stats/assistant/ask/', {'question': question})
        return r.json(), post, r

    def test_generic_query_runs_replays_and_exports(self):
        raw = {'mode': 'query', 'view': 'bar', 'title': 'الطلاب في كل حلقة',
               'query': {'entity': 'students', 'group_by': [{'field': 'circle_name'}],
                         'aggregations': [{'fn': 'count', 'label': 'عدد الطلاب'}]}}
        data, post, _r = self.ask(_gemini(raw))
        self.assertTrue(data['ok'], data)
        self.assertEqual(post.call_count, 1)
        self.assertEqual((data['result']['view'], data['spec']['mode']), ('bar', 'query'))
        self.assertEqual(data['result']['rows'], [['حلقة النور', 2], ['حلقة الهدى', 1]])
        self.assertTrue(AssistantQuery.objects.get().ok)
        again = self.client.post('/stats/assistant/run/', {'spec': json.dumps(data['spec'])}).json()
        self.assertEqual(again['result']['rows'], data['result']['rows'])               # بلا استدعاء للذكاء الاصطناعي
        for fmt, ctype in (('xlsx', 'spreadsheetml'), ('pdf', 'pdf')):
            x = self.client.post(f'/stats/assistant/export/{fmt}/', {'spec': json.dumps(data['spec'])})
            self.assertEqual(x.status_code, 200, fmt)
            self.assertIn(ctype, x['Content-Type'])

    def test_text_answer_needs_no_data_and_no_spec(self):
        data, post, _r = self.ask(_gemini({'mode': 'text', 'title': 'نسبة الحضور',
                                           'text': 'نسبة الحضور = (حاضر + متأخر) ÷ (أيام الدوام − بإذن).'}))
        self.assertEqual((data['ok'], data['kind'], data['spec']), (True, 'text', None))
        self.assertIn('أيام الدوام', data['result']['answer_text'])
        self.assertEqual(data['result']['view'], 'text')
        h = AssistantQuery.objects.get()
        self.assertEqual((h.ok, h.spec), (True, ''))

    def test_clarifying_question_is_returned_and_logged_as_unanswered(self):
        data, _post, _r = self.ask(_gemini({'mode': 'clarify', 'clarify_question': 'أي فترة تقصد؟',
                                            'clarify_options': ['هذا الشهر', 'هذا العام', '', 'كل الفترة', 'x', 'y']}))
        self.assertEqual((data['ok'], data['kind']), (True, 'clarify'))
        self.assertEqual(data['clarify']['options'], ['هذا الشهر', 'هذا العام', 'كل الفترة', 'x'])
        h = AssistantQuery.objects.get()
        self.assertFalse(h.ok)
        self.assertTrue(h.error.startswith('توضيح'))

    def test_refusal_is_reserved_for_unsupported_requests(self):
        data, _post, _r = self.ask(_gemini({'unsupported': True, 'reason': 'لا أستطيع حذف البيانات'}))
        self.assertEqual((data['ok'], data['code'], data['error']), (False, 'unsupported', 'لا أستطيع حذف البيانات'))
        self.assertFalse(AssistantQuery.objects.get().ok)

    def test_empty_clarify_or_text_reply_is_not_silently_executed(self):
        for args in ({'mode': 'clarify'}, {'mode': 'text', 'text': '   '}):
            data, post, r = self.ask(_gemini(args))
            self.assertEqual((r.status_code, data['ok'], data['code'], post.call_count), (400, False, 'invalid', 1))

    def test_assumptions_are_passed_to_the_user(self):
        raw = {'mode': 'query', 'assumptions': 'اعتبرتُ «المنتسبين» الطلاب النشطين',
               'query': {'entity': 'students', 'aggregations': ['count']}}
        data, _post, _r = self.ask(_gemini(raw))
        self.assertEqual(data['assumptions'], 'اعتبرتُ «المنتسبين» الطلاب النشطين')
        self.assertEqual(data['result']['rows'], [[3]])

    def test_a_bad_field_is_sent_back_once_and_repaired(self):
        bad = {'mode': 'query', 'query': {'entity': 'attendance', 'group_by': [{'field': 'weekday_name'}],
                                          'aggregations': ['count']}}
        good = {'mode': 'query', 'view': 'bar', 'query': {'entity': 'attendance',
                                                          'group_by': [{'field': 'date', 'bucket': 'weekday'}],
                                                          'aggregations': ['count']}}
        data, post, _r = self.ask(_gemini(bad), _gemini(good))
        self.assertEqual(post.call_count, 2)
        retry_body = json.dumps(post.call_args_list[1].kwargs['json'], ensure_ascii=False)
        self.assertIn('[تصحيح]', retry_body)
        self.assertIn('weekday_name', retry_body)
        self.assertTrue(data['ok'], data)
        self.assertEqual(data['spec']['group_by'], [{'field': 'date', 'bucket': 'weekday'}])
        self.assertEqual(data['warnings'], [])

    def test_unrepairable_question_fails_clearly_after_one_retry(self):
        nope = {'mode': 'query', 'query': {'entity': 'zzz'}}
        data, post, r = self.ask(_gemini(nope), _gemini(nope))
        self.assertEqual((post.call_count, r.status_code, data['ok'], data['code']), (2, 400, False, 'invalid'))
        self.assertFalse(AssistantQuery.objects.get().ok)

    def test_text_explanation_gets_aggregated_numbers_with_pseudonyms_only(self):
        first = _gemini({'mode': 'query', 'explain': True, 'query': {
            'entity': 'attendance', 'filters': [{'field': 'status', 'op': 'eq', 'value': 'absent'}],
            'group_by': ['student_name'], 'aggregations': [{'fn': 'count', 'label': 'الغيابات'}]}})
        second = _gemini({'text': 'أكثر الغياب عند طالب 1 بمقدار 2 مرتين.'}, name=ai_query.NARRATE_TOOL)
        data, post, _r = self.ask(first, second)
        self.assertEqual(post.call_count, 2)
        sent = json.dumps(post.call_args_list[1].kwargs['json'], ensure_ascii=False)
        for real in ('أنس', 'بلال', 'جابر'):
            self.assertNotIn(real, sent)                                              # لا أسماء تخرج من النظام
        self.assertIn('طالب 1', sent)
        self.assertEqual(data['result']['answer_text'], 'أكثر الغياب عند أنس بمقدار 2 مرتين.')   # تُستعاد محلياً
        self.assertEqual(data['result']['rows'][0], ['أنس', 2])

    def test_explanation_failure_never_breaks_the_table(self):
        first = _gemini({'mode': 'query', 'explain': True, 'query': {'entity': 'students', 'aggregations': ['count']}})
        data, post, _r = self.ask(first, _gemini({'unexpected': True}))
        self.assertEqual((data['ok'], data['result']['rows'], post.call_count), (True, [[3]], 2))
        self.assertNotIn('answer_text', data['result'])

    @override_settings(ASSISTANT_NARRATE=False)
    def test_explanations_can_be_switched_off(self):
        first = _gemini({'mode': 'query', 'explain': True, 'query': {'entity': 'students', 'aggregations': ['count']}})
        data, post, _r = self.ask(first)
        self.assertEqual((data['ok'], post.call_count), (True, 1))
        self.assertNotIn('answer_text', data['result'])

    def test_raw_lists_are_never_sent_for_explanation(self):
        first = _gemini({'mode': 'query', 'explain': True, 'query': {'entity': 'students', 'columns': ['student_name']}})
        data, post, _r = self.ask(first)
        self.assertEqual((data['ok'], post.call_count), (True, 1))                    # قائمة خام ⇒ لا استدعاء ثانٍ

    def test_failed_questions_report_groups_variants_and_counts(self):
        for q in ('أكثر الطلاب غيابا', 'اكثر الطلاب غيابا', 'سؤال آخر'):
            AssistantQuery.objects.create(user='adm', question=q, spec='', via='ai', rows=0, ok=False, error='خارج النطاق')
        AssistantQuery.objects.create(user='adm', question='سؤال ناجح', spec='{}', via='ai', rows=1, ok=True)
        rows = views.assistant_failure_rows()
        self.assertEqual([r['count'] for r in rows], [2, 1])
        self.assertEqual(rows[0]['users'], 1)
        page = self.client.get('/stats/assistant/failures/')
        self.assertContains(page, 'الطلاب غيابا')                                  # الصيغتان تُدمجان في سطر واحد
        self.assertNotContains(page, 'سؤال ناجح')
        self.assertContains(self.client.get('/stats/assistant/'), 'stats/assistant/failures')

    def test_old_stats_answers_still_work_without_a_mode(self):
        args = {'subject': 'students', 'group_by': 'person', 'metrics': ['absent'], 'period': 'all', 'view': 'bar'}
        data, post, _r = self.ask(_gemini(args))
        self.assertTrue(data['ok'], data)
        self.assertEqual((data['result']['mode'], data['result']['view'], post.call_count), ('stats', 'bar', 1))
        self.assertEqual(data['result']['columns'][0]['pii'], 'student')
        self.assertEqual(data['result']['rows'][0][0], 'أنس')
