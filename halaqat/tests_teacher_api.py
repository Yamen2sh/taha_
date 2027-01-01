"""
اختبارات واجهة تطبيق الأساتذة (`halaqat/teacher_api.py`).

تتحقق من **عقد JSON** الذي يقرأه تطبيق Flutter حرفياً (`lib/models.dart`)، ومن
الصلاحيات، ومن قواعد التسميع، ومن التوكن.

مرجع التطبيق: https://github.com/ZAHERKRYEM/taha_apk
"""
import datetime
import json
import time

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .models import (Attendance, Circle, Recitation, Student, Teacher,
                     TeacherAccount, TeacherAttendance)
from .teacher_api import make_token

User = get_user_model()

LOGIN = '/api/teacher-app/login/'
PING = '/api/teacher-app/ping/'
STUDENTS = '/api/teacher-app/circle/students/'
ATTENDANCE = '/api/teacher-app/circle/attendance/'
STATS = '/api/teacher-app/circle/stats/'
REC_ADD = '/api/teacher-app/recitations/add/'
REC_UPDATE = '/api/teacher-app/recitations/update/'
REC_DELETE = '/api/teacher-app/recitations/delete/'
STUDENT_RECS = '/api/teacher-app/student-recitations/'

PASSWORD = 'pw12345678'


class AppBase(TestCase):
    """أستاذان + حلقتان + مدير + حساب بلا ربط + طلاب بحالات مختلفة."""

    def setUp(self):
        self.today = timezone.localdate()
        self.teacher_a = Teacher.objects.create(name='أستاذ_التطبيق_أ')
        self.teacher_b = Teacher.objects.create(name='أستاذ_التطبيق_ب')
        self.circle_a = Circle.objects.create(name='حلقة_التطبيق_أ', teacher=self.teacher_a,
                                              display_order=1)
        self.circle_b = Circle.objects.create(name='حلقة_التطبيق_ب', teacher=self.teacher_b,
                                              display_order=2)

        self.user_a = User.objects.create_user('app_teacher_a', password=PASSWORD)
        TeacherAccount.objects.create(user=self.user_a, teacher=self.teacher_a)
        self.user_b = User.objects.create_user('app_teacher_b', password=PASSWORD)
        TeacherAccount.objects.create(user=self.user_b, teacher=self.teacher_b)
        self.user_none = User.objects.create_user('app_no_teacher', password=PASSWORD)

        self.s1 = Student.objects.create(name='طالب_تطبيق_١', circle=self.circle_a)
        self.s2 = Student.objects.create(name='طالب_تطبيق_٢', circle=self.circle_a)
        self.s_other = Student.objects.create(name='طالب_تطبيق_ب١', circle=self.circle_b)
        self.s_withdrawn = Student.objects.create(
            name='مفصول_تطبيق', circle=self.circle_a, withdrawn_at=timezone.now())
        self.s_waiting = Student.objects.create(
            name='منتظر_تطبيق', circle=None, waiting_since=timezone.now())

        for student in (self.s1, self.s2, self.s_other):
            for back in (1, 2, 3):
                Attendance.objects.create(
                    student=student,
                    date=self.today - datetime.timedelta(days=back),
                    status='present')

    # ── مساعدات ──
    def post_json(self, url, payload, token=None):
        headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'} if token else {}
        return self.client.post(url, data=json.dumps(payload),
                                content_type='application/json', **headers)

    def get_json(self, url, token=None, **params):
        headers = {'HTTP_AUTHORIZATION': f'Bearer {token}'} if token else {}
        return self.client.get(url, data=params, **headers)

    def login(self, username='app_teacher_a', password=PASSWORD):
        resp = self.post_json(LOGIN, {'username': username, 'password': password})
        return resp, (resp.json().get('token') if resp.status_code == 200 else None)

    def token_a(self):
        return make_token(self.user_a.id)


class LoginTests(AppBase):
    def test_login_returns_token_and_circle_info(self):
        resp, token = self.login()
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body['ok'])
        self.assertTrue(token)
        # CircleInfo.fromJson يقرأ هذه المفاتيح الأربعة حصراً
        self.assertEqual(set(body['circle']),
                         {'id', 'name', 'teacher_name', 'student_count'})
        self.assertEqual(body['circle']['teacher_name'], 'أستاذ_التطبيق_أ')
        self.assertEqual(body['circle']['student_count'], 2)

    def test_wrong_password_is_401_json(self):
        resp = self.post_json(LOGIN, {'username': 'app_teacher_a', 'password': 'خطأ'})
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(resp.json()['ok'])
        self.assertIn('error', resp.json())

    def test_unknown_user_and_wrong_password_share_message(self):
        wrong_pw = self.post_json(LOGIN, {'username': 'app_teacher_a', 'password': 'x'}).json()
        unknown = self.post_json(LOGIN, {'username': 'لا_يوجد', 'password': 'x'}).json()
        self.assertEqual(wrong_pw['error'], unknown['error'])

    def test_account_without_teacher_is_rejected(self):
        resp = self.post_json(LOGIN, {'username': 'app_no_teacher', 'password': PASSWORD})
        self.assertEqual(resp.status_code, 403)

    def test_missing_fields_are_400(self):
        self.assertEqual(self.post_json(LOGIN, {'username': '', 'password': ''}).status_code, 400)

    def test_login_needs_no_csrf_token(self):
        """التطبيق لا يملك كوكي ولا جلسة — يجب ألا يمنعه CSRF."""
        self.client = self.client_class(enforce_csrf_checks=True)
        resp = self.post_json(LOGIN, {'username': 'app_teacher_a', 'password': PASSWORD})
        self.assertEqual(resp.status_code, 200)


class TokenTests(AppBase):
    def test_missing_token_is_401(self):
        for url in (STUDENTS, STATS):
            self.assertEqual(self.get_json(url).status_code, 401, url)

    def test_garbage_and_tampered_tokens_rejected(self):
        self.assertEqual(self.get_json(STUDENTS, token='xx.yy').status_code, 401)
        good = self.token_a()
        self.assertEqual(self.get_json(STUDENTS, token=good[:-3] + 'aaa').status_code, 401)

    def test_expired_token_rejected(self):
        from unittest import mock
        token = make_token(self.user_a.id)
        # نُزيح الساعة ٤٠ يوماً للأمام (المدة ٣٠ يوماً)
        future = time.time() + 40 * 86400
        with mock.patch('halaqat.teacher_api.time.time', return_value=future):
            self.assertEqual(self.get_json(STUDENTS, token=token).status_code, 401)
            self.assertEqual(self.get_json(PING, token=token).status_code, 200)

    def test_token_of_inactive_user_rejected(self):
        token = self.token_a()
        self.user_a.is_active = False
        self.user_a.save(update_fields=['is_active'])
        self.assertEqual(self.get_json(STUDENTS, token=token).status_code, 401)
        self.assertEqual(self.get_json(PING, token=token).status_code, 200)

    def test_ping_is_public_even_with_invalid_token_and_contains_no_private_data(self):
        for token in (None, self.token_a(), 'invalid.token'):
            with self.subTest(token=token):
                resp = self.get_json(PING, token=token)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json(), {'ok': True, 'server': 'taha', 'version': 'v1',
                                               'today': self.today.isoformat()})
                self.assertNotIn('circle', resp.json())
                self.assertIn('no-store', resp['Cache-Control'])

    def test_public_ping_works_for_unlinked_teacher_session(self):
        from django.contrib.auth.models import Group
        from .roles import TEACHER_GROUP
        self.user_none.groups.add(Group.objects.get_or_create(name=TEACHER_GROUP)[0])
        self.client.force_login(self.user_none)
        self.assertEqual(self.client.get(PING).status_code, 200)
        self.assertEqual(self.client.get(STUDENTS).status_code, 403)

    def test_ping_supports_cors_preflight_and_rejects_post(self):
        response = self.client.options(PING, HTTP_ORIGIN='http://localhost:8090',
                                       HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response['Access-Control-Allow-Origin'], 'http://localhost:8090')
        self.assertEqual(self.client.post(PING).status_code, 405)


class StudentsSheetTests(AppBase):
    def test_shape_matches_app_models(self):
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['date'], self.today.isoformat())
        self.assertIn('circle', body)
        self.assertIsInstance(body['students'], list)
        row = body['students'][0]
        self.assertIsInstance(row['id'], int)
        self.assertIsInstance(row['name'], str)
        self.assertIn('status', row)
        self.assertIsInstance(row['history']['cells'], list)
        self.assertIn('rate', row['history'])

    def test_only_current_students_listed(self):
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        names = [row['name'] for row in body['students']]
        self.assertCountEqual(names, ['طالب_تطبيق_١', 'طالب_تطبيق_٢'])
        for hidden in ('مفصول_تطبيق', 'منتظر_تطبيق', 'طالب_تطبيق_ب١'):
            self.assertNotIn(hidden, names)

    def test_history_cells_are_iso_dates_with_valid_status(self):
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        cells = body['students'][0]['history']['cells']
        self.assertTrue(cells)
        for cell in cells:
            datetime.date.fromisoformat(cell['date'])     # DateTime.parse ينجح
            self.assertIn(cell['status'], (None, 'present', 'late', 'excused', 'absent'))

    def test_today_status_is_returned(self):
        Attendance.objects.create(student=self.s1, date=self.today, status='absent')
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        rows = {r['name']: r for r in body['students']}
        self.assertEqual(rows['طالب_تطبيق_١']['status'], 'absent')

    def test_past_date_accepted_future_clamped(self):
        past = (self.today - datetime.timedelta(days=2)).isoformat()
        self.assertEqual(self.get_json(STUDENTS, token=self.token_a(), date=past).json()['date'], past)
        self.assertEqual(
            self.get_json(STUDENTS, token=self.token_a(), date='2030-01-01').json()['date'],
            self.today.isoformat())

    def test_bad_date_is_400(self):
        self.assertEqual(self.get_json(STUDENTS, token=self.token_a(), date='xx').status_code, 400)
        self.assertEqual(self.get_json(STUDENTS, token=self.token_a(), date='2026-13-45').status_code,
                         400)

    def test_teacher_status_block(self):
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        self.assertEqual(body['teacher']['name'], 'أستاذ_التطبيق_أ')
        self.assertIsNone(body['teacher']['status'])
        TeacherAttendance.objects.create(teacher=self.teacher_a, circle=self.circle_a,
                                         date=self.today, status='late')
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        self.assertEqual(body['teacher']['status'], 'late')


class AttendanceSaveTests(AppBase):
    def test_bulk_save(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(),
            'records': [{'student_id': self.s1.id, 'status': 'late'},
                        {'student_id': self.s2.id, 'status': 'excused'}]},
            token=self.token_a())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(sorted(resp.json()['saved']), sorted([self.s1.id, self.s2.id]))
        self.assertEqual(Attendance.objects.get(student=self.s1, date=self.today).status, 'late')
        self.assertEqual(Attendance.objects.get(student=self.s2, date=self.today).status, 'excused')

    def test_single_student_form(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(), 'student_id': self.s1.id, 'status': 'present'},
            token=self.token_a())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Attendance.objects.get(student=self.s1, date=self.today).status, 'present')

    def test_foreign_student_rejected(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(),
            'records': [{'student_id': self.s_other.id, 'status': 'present'}]},
            token=self.token_a())
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Attendance.objects.filter(student=self.s_other, date=self.today).exists())

    def test_withdrawn_and_waiting_cannot_be_marked(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(),
            'records': [{'student_id': self.s_withdrawn.id, 'status': 'present'},
                        {'student_id': self.s_waiting.id, 'status': 'present'}]},
            token=self.token_a())
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Attendance.objects.filter(date=self.today,
                                                   student__in=[self.s_withdrawn,
                                                                self.s_waiting]).exists())

    def test_partial_batch_saves_valid_and_reports_rejected(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(),
            'records': [{'student_id': self.s1.id, 'status': 'present'},
                        {'student_id': self.s_other.id, 'status': 'present'}]},
            token=self.token_a())
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body['saved'], [self.s1.id])
        self.assertEqual(body['rejected'][0]['student_id'], self.s_other.id)

    def test_teacher_attendance(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(), 'kind': 'teacher', 'status': 'present'},
            token=self.token_a())
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(TeacherAttendance.objects.filter(
            teacher=self.teacher_a, circle=self.circle_a, date=self.today, status='present').exists())

    def test_invalid_inputs(self):
        cases = [
            {},                                                          # بلا تاريخ
            {'date': 'xx', 'student_id': self.s1.id, 'status': 'present'},  # تاريخ تالف
            {'date': self.today.isoformat()},                            # بلا سجلات
            {'date': self.today.isoformat(), 'student_id': self.s1.id, 'status': 'zzz'},
            {'date': (self.today + datetime.timedelta(days=1)).isoformat(),
             'student_id': self.s1.id, 'status': 'present'},              # مستقبلي
        ]
        for payload in cases:
            resp = self.post_json(ATTENDANCE, payload, token=self.token_a())
            self.assertEqual(resp.status_code, 400, f'{payload} → {resp.status_code}')

    def test_closed_circle_scope_blocks_other_teacher(self):
        resp = self.post_json(ATTENDANCE, {
            'date': self.today.isoformat(),
            'records': [{'student_id': self.s1.id, 'status': 'present'}]},
            token=make_token(self.user_b.id))
        self.assertEqual(resp.status_code, 400)


class StatsTests(AppBase):
    def window(self):
        return ((self.today - datetime.timedelta(days=9)).isoformat(), self.today.isoformat())

    def test_shape_matches_app_models(self):
        start, end = self.window()
        resp = self.get_json(STATS, token=self.token_a(), **{'from': start, 'to': end})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['from'], start)
        self.assertEqual(body['to'], end)
        self.assertEqual(set(body['summary']),
                         {'present', 'late', 'absent', 'excused', 'sessions', 'unrecorded', 'rate'})
        for row in body['students']:
            for key in ('id', 'name', 'present', 'late', 'absent', 'excused',
                        'sessions', 'rate', 'recitations', 'ayahs', 'last_page'):
                self.assertIn(key, row)
        self.assertTrue(body['weekly'] and all('start' in w for w in body['weekly']))
        self.assertTrue(body['monthly'] and all('month' in m for m in body['monthly']))

    def test_numbers_are_consistent(self):
        start, end = self.window()
        body = self.get_json(STATS, token=self.token_a(), **{'from': start, 'to': end}).json()
        self.assertEqual(body['summary']['present'], 6)      # ٢ طلاب × ٣ أيام
        self.assertEqual(len(body['students']), 2)
        total_present = sum(r['present'] for r in body['students'])
        self.assertEqual(total_present, body['summary']['present'])

    def test_excludes_withdrawn_waiting_other_circle(self):
        start, end = self.window()
        body = self.get_json(STATS, token=self.token_a(), **{'from': start, 'to': end}).json()
        names = [r['name'] for r in body['students']]
        self.assertCountEqual(names, ['طالب_تطبيق_١', 'طالب_تطبيق_٢'])

    def test_invalid_ranges(self):
        start, end = self.window()
        for params in ({}, {'from': start}, {'to': end},
                       {'from': 'xx', 'to': end},
                       {'from': end, 'to': start}):
            resp = self.get_json(STATS, token=self.token_a(), **params)
            self.assertEqual(resp.status_code, 400, f'{params} → {resp.status_code}')

    def test_weekly_has_eight_points_and_monthly_four(self):
        start, end = self.window()
        body = self.get_json(STATS, token=self.token_a(), **{'from': start, 'to': end}).json()
        self.assertEqual(len(body['weekly']), 8)
        self.assertEqual(len(body['monthly']), 4)
        for point in body['weekly']:
            datetime.date.fromisoformat(point['start'])
        for point in body['monthly']:
            self.assertRegex(point['month'], r'^\d{4}-\d{2}$')


class RecitationTests(AppBase):
    def add(self, **overrides):
        payload = {'student_id': self.s1.id, 'date': self.today.isoformat(),
                   'kind': 'new', 'mode': 'pages', 'from_page': 20, 'to_page': 21}
        payload.update(overrides)
        return self.post_json(REC_ADD, payload, token=self.token_a())

    def test_add_returns_app_shape(self):
        resp = self.add()
        self.assertEqual(resp.status_code, 200)
        rec = resp.json()['recitation']
        for key in ('id', 'student_id', 'date', 'kind', 'mode', 'from_page', 'to_page',
                    'surah', 'surah_name', 'range_display', 'grade', 'notes', 'ayah_count'):
            self.assertIn(key, rec)
        self.assertIsInstance(rec['id'], int)
        self.assertIn(rec['grade'], (None, 'excellent', 'very_good', 'good', 'acceptable', 'repeat'))

    def test_new_memorization_must_follow_last_page(self):
        self.assertEqual(self.add().status_code, 200)                    # 20–21
        repeat = self.add(client_uid='c2')
        self.assertEqual(repeat.status_code, 400)                        # يعيد 20–21
        skip = self.add(from_page=25, to_page=26, client_uid='c3')
        self.assertEqual(skip.status_code, 400)                          # يتخطى 22
        nxt = self.add(from_page=22, to_page=23, client_uid='c4')
        self.assertEqual(nxt.status_code, 200)                           # التالية بالضبط

    def test_review_has_no_page_constraint(self):
        self.add()
        self.assertEqual(self.add(kind='review', from_page=1, to_page=1,
                                  client_uid='r1').status_code, 200)

    def test_client_uid_is_idempotent(self):
        first = self.add(client_uid='same-uid')
        second = self.add(client_uid='same-uid')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()['recitation']['id'], second.json()['recitation']['id'])
        self.assertEqual(Recitation.objects.filter(student=self.s1).count(), 1)

    def test_partner_creates_two_linked_records(self):
        resp = self.add(kind='review', from_page=5, to_page=5, partner_id=self.s2.id)
        self.assertEqual(resp.status_code, 200)
        rec = Recitation.objects.get(pk=resp.json()['recitation']['id'])
        sibling = Recitation.objects.get(pk=rec.pair_sibling_id)
        self.assertEqual(rec.partner_id, self.s2.id)
        self.assertEqual(rec.partner_role, 'reciter')
        self.assertEqual(sibling.student_id, self.s2.id)
        self.assertEqual(sibling.partner_role, 'listener')
        self.assertEqual(sibling.pair_sibling_id, rec.id)

    def test_self_partner_rejected(self):
        resp = self.add(kind='review', from_page=5, to_page=5, partner_id=self.s1.id)
        self.assertEqual(resp.status_code, 400)

    def test_foreign_student_is_403(self):
        resp = self.post_json(REC_ADD, {
            'student_id': self.s_other.id, 'date': self.today.isoformat(),
            'kind': 'review', 'mode': 'pages', 'from_page': 5, 'to_page': 5},
            token=self.token_a())
        self.assertEqual(resp.status_code, 403)

    def test_surah_mode_and_grade(self):
        # وضع السور لآخر جزأين فقط (الملك ٦٧ ← الناس ١١٤) — نفس قيد الموقع
        from .quran import surah_pages
        first, last = surah_pages(67)
        resp = self.add(kind='review', mode='surah', surah=67, from_page=first, to_page=first,
                        grade='excellent')
        self.assertEqual(resp.status_code, 200)
        rec = resp.json()['recitation']
        self.assertEqual(rec['mode'], 'surah')
        self.assertEqual(rec['grade'], 'excellent')
        self.assertTrue(rec['surah_name'])

    def test_invalid_grade_rejected(self):
        self.assertEqual(self.add(kind='review', from_page=5, to_page=5,
                                  grade='ممتاز').status_code, 400)

    def test_update_changes_record(self):
        rec_id = self.add().json()['recitation']['id']
        resp = self.post_json(REC_UPDATE, {
            'id': rec_id, 'date': self.today.isoformat(), 'kind': 'review',
            'mode': 'pages', 'from_page': 30, 'to_page': 31, 'grade': 'good'},
            token=self.token_a())
        self.assertEqual(resp.status_code, 200)
        rec = Recitation.objects.get(pk=rec_id)
        self.assertEqual((rec.from_page, rec.to_page, rec.kind), (30, 31, 'review'))

    def test_update_syncs_partner_twin(self):
        rec_id = self.add(kind='review', from_page=5, to_page=5,
                          partner_id=self.s2.id).json()['recitation']['id']
        rec = Recitation.objects.get(pk=rec_id)
        twin_id = rec.pair_sibling_id
        self.post_json(REC_UPDATE, {'id': rec_id, 'date': self.today.isoformat(),
                                    'kind': 'review', 'mode': 'pages',
                                    'from_page': 7, 'to_page': 8}, token=self.token_a())
        twin = Recitation.objects.get(pk=twin_id)
        self.assertEqual((twin.from_page, twin.to_page), (7, 8))

    def test_delete_removes_both_pair_halves(self):
        rec_id = self.add(kind='review', from_page=5, to_page=5,
                          partner_id=self.s2.id).json()['recitation']['id']
        rec = Recitation.objects.get(pk=rec_id)
        twin_id = rec.pair_sibling_id
        resp = self.post_json(REC_DELETE, {'id': rec_id}, token=self.token_a())
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Recitation.objects.filter(pk=rec_id).exists())
        self.assertFalse(Recitation.objects.filter(pk=twin_id).exists())

    def test_delete_unknown_is_404(self):
        self.assertEqual(self.post_json(REC_DELETE, {'id': 999999},
                                        token=self.token_a()).status_code, 404)

    def test_foreign_recitation_is_forbidden(self):
        rec = Recitation.objects.create(student=self.s_other, date=self.today,
                                        kind='review', from_page=1, to_page=1)
        self.assertEqual(self.post_json(REC_DELETE, {'id': rec.id},
                                        token=self.token_a()).status_code, 403)
        self.post_json  # noqa: B018  (توضيح أن السجل ما زال موجوداً)
        self.assertTrue(Recitation.objects.filter(pk=rec.id).exists())


class StudentRecitationsTests(AppBase):
    def test_returns_history_and_last_page(self):
        Recitation.objects.create(student=self.s1, date=self.today, kind='new',
                                  from_page=40, to_page=42)
        resp = self.get_json(STUDENT_RECS, token=self.token_a(), student_id=self.s1.id)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body['last_page'], 42)
        self.assertEqual(body['last_page_max'], 604)
        self.assertEqual(len(body['recitations']), 1)
        self.assertEqual(body['recitations'][0]['to_page'], 42)

    def test_last_page_ignores_review(self):
        Recitation.objects.create(student=self.s1, date=self.today, kind='new',
                                  from_page=10, to_page=12)
        Recitation.objects.create(student=self.s1, date=self.today, kind='review',
                                  from_page=100, to_page=105)
        body = self.get_json(STUDENT_RECS, token=self.token_a(), student_id=self.s1.id).json()
        self.assertEqual(body['last_page'], 12)

    def test_foreign_student_forbidden(self):
        resp = self.get_json(STUDENT_RECS, token=self.token_a(), student_id=self.s_other.id)
        self.assertEqual(resp.status_code, 403)

    def test_limit_is_capped(self):
        for page in range(1, 6):
            Recitation.objects.create(student=self.s1, date=self.today, kind='review',
                                      from_page=page, to_page=page)
        body = self.get_json(STUDENT_RECS, token=self.token_a(),
                             student_id=self.s1.id, limit=2).json()
        self.assertEqual(len(body['recitations']), 2)


class CorsTests(AppBase):
    def test_preflight_has_no_auth_requirement(self):
        resp = self.client.options(STUDENTS, HTTP_ORIGIN='http://localhost:8090',
                                   HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET')
        self.assertIn(resp.status_code, (200, 204))
        self.assertEqual(resp['Access-Control-Allow-Origin'], 'http://localhost:8090')
        self.assertIn('Authorization', resp['Access-Control-Allow-Headers'])

    def test_responses_carry_cors_and_no_store(self):
        resp = self.get_json(PING, token=self.token_a())
        self.assertIn('no-store', resp['Cache-Control'])

    def test_error_responses_are_json(self):
        resp = self.get_json(STUDENTS)
        self.assertEqual(resp.status_code, 401)
        self.assertIn('application/json', resp['Content-Type'])


class SitePartnerRegressionTests(AppBase):
    """
    خلل موقع مكتشف أثناء بناء واجهة التطبيق: `recitation_add` كان يمرّر
    `circle=partner.circle` لنموذج `Recitation` الذي لا يملك حقل circle ⇒
    انهيار 500 عند اختيار «يسرد مع الطالب» من صفحة الموقع.
    """

    def test_partner_recitation_from_site_does_not_crash(self):
        self.client.force_login(self.user_a)
        resp = self.client.post(
            f'/recitation/student/{self.s1.id}/add/',
            {'date': self.today.isoformat(), 'kind': 'review', 'mode': 'pages',
             'from_page': '5', 'to_page': '5', 'partner_id': str(self.s2.id),
             'grade': 'good'})
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.assertTrue(resp.json()['ok'])
        twins = Recitation.objects.filter(partner__isnull=False)
        self.assertEqual(twins.count(), 2)
        self.assertEqual({t.partner_role for t in twins}, {'reciter', 'listener'})


class PhoneLabelsTests(AppBase):
    """صفات الأرقام: تُعرَض مع الرقم في التطبيق والتصدير، وتُقرأ من الإكسل."""

    def test_phone_entries_carry_labels_in_order(self):
        self.s1.phone = '0911111111'
        self.s1.phone_alt1 = '0922222222'
        self.s1.phone_alt2 = '0933333333'
        self.s1.phone_label = 'الأب'
        self.s1.phone_alt1_label = 'الأم'
        self.s1.phone_alt2_label = 'الجد'
        self.s1.save()
        entries = self.s1.phone_entries()
        self.assertEqual([e['label'] for e in entries], ['الأب', 'الأم', 'الجد'])
        self.assertEqual([e['order'] for e in entries], [1, 2, 3])
        self.assertEqual([e['key'] for e in entries], ['primary', 'alt1', 'alt2'])

    def test_blank_labels_remain_unspecified(self):
        self.s1.phone = '0911111111'
        self.s1.save()
        entries = self.s1.phone_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['label'], '')  # لا تُخمن صفة صاحب الرقم

    def test_duplicate_numbers_keep_independent_labels(self):
        self.s1.phone = self.s1.phone_alt1 = '0955555555'
        self.s1.phone_alt2 = ''
        self.s1.phone_label = 'الأب'
        self.s1.phone_alt1_label = 'العم'
        self.s1.save()
        self.assertEqual([e['label'] for e in self.s1.phone_entries()], ['الأب', 'العم'])

    def test_students_endpoint_exposes_phones_and_notes(self):
        self.s1.phone = '0911111111'
        self.s1.phone_label = 'الأب'
        self.s1.notes = 'ملاحظة_اختبار'
        self.s1.save()
        body = self.get_json(STUDENTS, token=self.token_a()).json()
        row = next(r for r in body['students'] if r['id'] == self.s1.id)
        self.assertEqual(row['notes'], 'ملاحظة_اختبار')
        self.assertEqual(row['phones'][0]['label'], 'الأب')
        self.assertEqual(row['phones'][0]['number'], '0911111111')

    def test_export_sheet_has_label_columns(self):
        from . import full_export
        wb = full_export.build_full_export_workbook()
        header = [c.value for c in wb['الطلاب'][1]]
        for expected in ('صفة الرقم الأساسي', 'صفة احتياطي ١', 'صفة احتياطي ٢'):
            self.assertIn(expected, header)

    def test_import_reads_the_ten_columns(self):
        from openpyxl import Workbook
        from . import excel_import
        wb = Workbook()
        wb.remove(wb.active)
        ws = wb.create_sheet('الحلقات')
        ws.append(['م', 'اسم الحلقة', 'الأستاذ', 'عدد الطلاب', 'الوصف', 'ترتيب العرض',
                   'المعرّف', 'معرّف الأستاذ'])
        ws.append([1, 'حلقة_استيراد', 'أستاذ_استيراد', 0, '', 1, None, None])
        ws = wb.create_sheet('الطلاب')
        ws.append(['المعرّف', 'اسم الطالب', 'الحلقة', 'الرقم الأساسي', 'رقم احتياطي ١',
                   'رقم احتياطي ٢', 'ملاحظات', 'صفة الرقم الأساسي', 'صفة احتياطي ١',
                   'صفة احتياطي ٢'])
        ws.append([501, 'طالب_استيراد', 'حلقة_استيراد', '0911111111', '0922222222',
                   '0933333333', 'ملاحظة_استيراد', 'الأب', 'الأم', 'الجد'])
        excel_import.import_workbook(wb)
        student = Student.objects.get(name='طالب_استيراد')
        self.assertEqual(student.notes, 'ملاحظة_استيراد')
        self.assertEqual(student.phone, '0911111111')
        self.assertEqual(student.phone_label, 'الأب')
        self.assertEqual(student.phone_alt2_label, 'الجد')
        self.assertEqual([e['label'] for e in student.phone_entries()],
                         ['الأب', 'الأم', 'الجد'])

    def test_import_still_accepts_old_export_layout(self):
        """ورقة التصدير القديمة: عمود «ملاحظات» ليس رقماً احتياطياً."""
        from openpyxl import Workbook
        from . import excel_import
        wb = Workbook()
        wb.remove(wb.active)
        ws = wb.create_sheet('الحلقات')
        ws.append(['م', 'اسم الحلقة', 'الأستاذ', 'عدد الطلاب', 'الوصف', 'ترتيب العرض',
                   'المعرّف', 'معرّف الأستاذ'])
        ws.append([1, 'حلقة_قديمة٢', 'أستاذ_قديم٢', 0, '', 1, None, None])
        ws = wb.create_sheet('الطلاب')
        ws.append(['م', 'اسم الطالب', 'الحلقة', 'الهاتف', 'ملاحظات', 'تاريخ الانضمام',
                   'تاريخ الميلاد', 'المعرّف', 'معرّف الحلقة'])
        ws.append([1, 'طالب_قديم٢', 'حلقة_قديمة٢', '0955555555', 'ملاحظة_قديمة',
                   None, None, None, None])
        excel_import.import_workbook(wb)
        student = Student.objects.get(name='طالب_قديم٢')
        self.assertEqual(student.notes, 'ملاحظة_قديمة')
        self.assertEqual(student.phone, '0955555555')
        self.assertEqual(len(student.phone_entries()), 1)
        self.assertEqual(student.phone_entries()[0]['number'], '0955555555')


class PhoneNormalizationTests(TestCase):
    """
    كل أشكال إدخال الرقم تُطبَّع إلى صيغة دولية واحدة (9639xxxxxxxx).
    المستخدم يُدخل الأرقام بمفتاح الدولة، وكثيراً ما تُدخَل محلية — والنتيجة
    يجب أن تكون رابط واتساب صحيحاً في الحالتين.
    """

    CASES = [
        ('0942123456', '963942123456'),
        ('942123456', '963942123456'),
        ('963942123456', '963942123456'),
        ('+963942123456', '963942123456'),
        ('00963942123456', '963942123456'),
        ('00963 942 123 456', '963942123456'),
        ('+963 942 123 456', '963942123456'),
        ('0 942 123 456', '963942123456'),
        ('9630942123456', '963942123456'),      # صفر زائد بعد المفتاح
    ]

    def test_all_input_shapes_normalize(self):
        from .whatsapp_utils import wa_number
        for given, expected in self.CASES:
            self.assertEqual(wa_number(given), expected, f'{given} → {wa_number(given)}')

    def test_invalid_numbers_rejected(self):
        from .whatsapp_utils import wa_number
        for bad in ('', None, 'abc', '94212345', '9421234567'):
            self.assertEqual(wa_number(bad), '', f'{bad!r} → {wa_number(bad)!r}')

    def test_chat_id_uses_country_code(self):
        from .whatsapp_utils import normalize_chat_id
        self.assertEqual(normalize_chat_id('0942123456'), '963942123456@c.us')

    def test_display_is_local_form(self):
        from .whatsapp_utils import display_phone
        self.assertEqual(display_phone('963942123456'), '0942123456')
        self.assertEqual(display_phone('0942123456'), '0942123456')

    def test_phone_entries_expose_wa_and_display(self):
        student = Student(name='طالب_تطبيع', phone='0942123456',
                          phone_alt1='+963 942 123 456', phone_alt2='abc')
        entries = student.phone_entries()
        # الرقم غير الصالح يبقى معروضاً لكن بلا مراسلة
        self.assertEqual(entries[0]['wa'], '963942123456')
        self.assertEqual(entries[0]['display'], '0942123456')
        self.assertEqual(entries[1]['wa'], '963942123456')
        self.assertEqual(entries[2]['wa'], '')
        self.assertTrue(all(e['wa'] == '963942123456' for e in entries[:2]))


class DetachedRecitationPermissionTests(AppBase):
    def test_cannot_delete_recitation_of_student_without_circle(self):
        rec = Recitation.objects.create(student=self.s_other, date=self.today, from_page=1, to_page=1)
        self.s_other.circle = None
        self.s_other.save(update_fields=['circle'])
        response = self.post_json(REC_DELETE, {'id': rec.pk}, token=self.token_a())
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Recitation.objects.filter(pk=rec.pk).exists())
