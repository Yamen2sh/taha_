"""
اختبارات واجهة REST للأستاذ — تطبيق مستقل لا يمسّ الصفحات القائمة.

تغطّي: الصلاحيات (مشاهد/مجهول/أستاذ لحلقة غيره)، صفحة الحلقة، حفظ الحضور،
والإحصاءات الخاصة بالأستاذ، واستبعاد المفصول والمنتظر والموقوف من كل رقم.
"""
import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from ..models import (Attendance, Circle, Student, Teacher, TeacherAccount,
                      TeacherAttendance)

User = get_user_model()

CIRCLES = 'teacher_api:circles'
STATS = 'teacher_api:stats'
STATS_META = 'teacher_api:stats_meta'


def detail(circle_id):
    return reverse('teacher_api:circle_detail', args=[circle_id])


def attendance(circle_id):
    return reverse('teacher_api:circle_attendance', args=[circle_id])


class APITestBase(TestCase):
    """يبني: مديراً + أستاذين بحلقتين + مشاهداً + طلاباً بحالات مختلفة."""

    def setUp(self):
        self.today = timezone.localdate()
        self.teacher_a = Teacher.objects.create(name='أستاذ_أ')
        self.teacher_b = Teacher.objects.create(name='أستاذ_ب')
        self.circle_a = Circle.objects.create(name='حلقة_أ', teacher=self.teacher_a, display_order=1)
        self.circle_b = Circle.objects.create(name='حلقة_ب', teacher=self.teacher_b, display_order=2)

        self.admin = User.objects.create_superuser('مدير_اختبار', password='pw123456789')
        self.user_a = User.objects.create_user('استاذ_أ', password='pw123456789')
        self.user_b = User.objects.create_user('استاذ_ب', password='pw123456789')
        TeacherAccount.objects.create(user=self.user_a, teacher=self.teacher_a)
        TeacherAccount.objects.create(user=self.user_b, teacher=self.teacher_b)

        self.s_a1 = Student.objects.create(name='طالب_أ١', circle=self.circle_a)
        self.s_a2 = Student.objects.create(name='طالب_أ٢', circle=self.circle_a)
        self.s_b1 = Student.objects.create(name='طالب_ب١', circle=self.circle_b)
        self.s_withdrawn = Student.objects.create(
            name='مفصول_اختبار', circle=self.circle_a, withdrawn_at=timezone.now())
        self.s_waiting = Student.objects.create(
            name='منتظر_اختبار', circle=None, waiting_since=timezone.now())
        self.s_parked = Student.objects.create(
            name='موقوف_اختبار', circle=self.circle_a, parked_at=timezone.now())

        for s in (self.s_a1, self.s_a2, self.s_b1):
            for i in (1, 2, 3):
                Attendance.objects.create(
                    student=s, date=self.today - datetime.timedelta(days=i), status='present')
        Attendance.objects.create(student=self.s_a1, date=self.today, status='absent')

    def login(self, user):
        self.client.force_login(user)
        return self.client

    # ── مساعدات ──
    def assertForbidden(self, resp):
        self.assertEqual(resp.status_code, 403, resp.content[:400])

    def assertOk(self, resp):
        self.assertEqual(resp.status_code, 200, resp.content[:400])


class AuthTests(APITestBase):
    def test_anonymous_denied_both_surfaces(self):
        for url in (reverse(CIRCLES), reverse(STATS), reverse(STATS_META)):
            resp = self.client.get(url)
            self.assertIn(resp.status_code, (401, 403), f'{url} → {resp.status_code}')

    def test_viewer_account_denied_with_json_not_redirect(self):
        viewer = User.objects.create_user('مشاهد_اختبار', password='pw123456789')
        from django.contrib.auth.models import Group
        group, _ = Group.objects.get_or_create(name='مشاهد')
        viewer.groups.add(group)
        self.login(viewer)
        for url in (reverse(CIRCLES), reverse(STATS), reverse(STATS_META)):
            resp = self.client.get(url)
            self.assertForbidden(resp)

    def test_teacher_sees_only_own_circles_in_list(self):
        self.login(self.user_a)
        data = self.client.get(reverse(CIRCLES)).json()
        self.assertEqual(data['count'], 1)
        self.assertEqual([c['name'] for c in data['circles']], ['حلقة_أ'])

    def test_teacher_cannot_open_foreign_circle(self):
        self.login(self.user_a)
        self.assertForbidden(self.client.get(detail(self.circle_b.id)))

    def test_teacher_cannot_save_attendance_on_foreign_circle(self):
        self.login(self.user_a)
        resp = self.client.post(attendance(self.circle_b.id), {
            'student_id': self.s_b1.id, 'status': 'present',
            'date': self.today.isoformat()})
        self.assertForbidden(resp)

    def test_admin_can_open_every_circle(self):
        self.login(self.admin)
        for cid in (self.circle_a.id, self.circle_b.id):
            self.assertOk(self.client.get(detail(cid)))

    def test_missing_circle_is_404(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(detail(999999)).status_code, 404)


class CirclePageTests(APITestBase):
    def test_list_reports_today_counts(self):
        self.login(self.user_a)
        data = self.client.get(reverse(CIRCLES)).json()
        self.assertEqual(data['today'], self.today.isoformat())
        circle = data['circles'][0]
        self.assertEqual(circle['students_count'], 2)          # المفصول/الموقوف خارج العدد
        self.assertEqual(circle['today']['absent'], 1)
        self.assertEqual(circle['today']['recorded'], 1)
        self.assertFalse(circle['today']['complete'])

    def test_detail_lists_current_students_only(self):
        self.login(self.user_a)
        data = self.client.get(detail(self.circle_a.id)).json()
        names = [row['student']['name'] for row in data['students']]
        self.assertCountEqual(names, ['طالب_أ١', 'طالب_أ٢'])
        for hidden in ('مفصول_اختبار', 'منتظر_اختبار', 'موقوف_اختبار'):
            self.assertNotIn(hidden, names)

    def test_detail_carries_status_history_and_counts(self):
        self.login(self.user_a)
        data = self.client.get(detail(self.circle_a.id)).json()
        rows = {r['student']['name']: r for r in data['students']}
        first = rows['طالب_أ١']
        self.assertEqual(first['status'], 'absent')
        self.assertEqual(first['status_display'], 'غائب')
        self.assertEqual(len(first['history']['weeks']), 4)
        self.assertEqual(data['counts']['absent'], 1)
        self.assertEqual(data['counts']['unrecorded'], 1)
        self.assertEqual(data['circle']['students_count'], 2)

    def test_detail_accepts_past_date_and_clamps_future(self):
        self.login(self.user_a)
        past = (self.today - datetime.timedelta(days=1)).isoformat()
        data = self.client.get(f'{detail(self.circle_a.id)}?date={past}').json()
        self.assertEqual(data['date'], past)
        future = (self.today + datetime.timedelta(days=5)).isoformat()
        data = self.client.get(f'{detail(self.circle_a.id)}?date={future}').json()
        self.assertEqual(data['date'], self.today.isoformat())

    def test_detail_garbage_date_falls_back_to_today(self):
        self.login(self.user_a)
        data = self.client.get(f'{detail(self.circle_a.id)}?date=ليس-تاريخا').json()
        self.assertEqual(data['date'], self.today.isoformat())


class AttendanceSaveTests(APITestBase):
    def test_single_student_saved(self):
        self.login(self.user_a)
        resp = self.client.post(attendance(self.circle_a.id), {
            'student_id': self.s_a2.id, 'status': 'late', 'date': self.today.isoformat()})
        self.assertOk(resp)
        self.assertEqual(resp.json()['saved'], [self.s_a2.id])
        self.assertEqual(Attendance.objects.get(student=self.s_a2, date=self.today).status, 'late')

    def test_bulk_save_updates_all(self):
        self.login(self.user_a)
        resp = self.client.post(attendance(self.circle_a.id), {
            'student_ids': [self.s_a1.id, self.s_a2.id], 'status': 'present',
            'date': self.today.isoformat()})
        self.assertOk(resp)
        self.assertEqual(sorted(resp.json()['saved']), sorted([self.s_a1.id, self.s_a2.id]))
        self.assertEqual(
            Attendance.objects.filter(student__in=[self.s_a1, self.s_a2], date=self.today,
                                      status='present').count(), 2)

    def test_foreign_student_rejected_but_others_saved(self):
        self.login(self.user_a)
        resp = self.client.post(attendance(self.circle_a.id), {
            'student_ids': [self.s_a1.id, self.s_b1.id], 'status': 'present',
            'date': self.today.isoformat()})
        self.assertOk(resp)
        body = resp.json()
        self.assertEqual(body['saved'], [self.s_a1.id])
        self.assertEqual(body['rejected'], [self.s_b1.id])
        self.assertFalse(Attendance.objects.filter(student=self.s_b1, date=self.today).exists())

    def test_withdrawn_and_parked_students_cannot_be_marked(self):
        self.login(self.user_a)
        resp = self.client.post(attendance(self.circle_a.id), {
            'student_ids': [self.s_withdrawn.id, self.s_parked.id], 'status': 'present',
            'date': self.today.isoformat()})
        self.assertEqual(resp.status_code, 400, resp.content[:300])
        self.assertCountEqual(resp.json()['rejected'],
                              [self.s_withdrawn.id, self.s_parked.id])

    def test_bad_status_and_missing_ids_rejected(self):
        self.login(self.user_a)
        bad_status = self.client.post(attendance(self.circle_a.id), {
            'student_id': self.s_a1.id, 'status': 'غير-معروف', 'date': self.today.isoformat()})
        self.assertEqual(bad_status.status_code, 400)
        no_ids = self.client.post(attendance(self.circle_a.id), {
            'status': 'present', 'date': self.today.isoformat()})
        self.assertEqual(no_ids.status_code, 400)

    def test_future_date_rejected(self):
        self.login(self.user_a)
        future = (self.today + datetime.timedelta(days=1)).isoformat()
        resp = self.client.post(attendance(self.circle_a.id), {
            'student_id': self.s_a1.id, 'status': 'present', 'date': future})
        self.assertEqual(resp.status_code, 400)

    def test_post_without_circle_in_path_is_405(self):
        self.login(self.user_a)
        resp = self.client.post(reverse(CIRCLES), {'status': 'present'})
        self.assertEqual(resp.status_code, 405)


class StatsTests(APITestBase):
    def test_stats_shape_and_numbers(self):
        self.login(self.user_a)
        data = self.client.get(reverse(STATS)).json()
        self.assertEqual(set(data), {'period', 'scope', 'sort', 'students', 'staff', 'sabr'})
        students = data['students']
        self.assertEqual(students['summary']['people_total'], 2)
        self.assertEqual(students['summary']['counts']['present'], 6)   # 2 طلاب × 3 أيام
        self.assertEqual(students['summary']['counts']['absent'], 1)
        self.assertEqual(students['summary']['rate'], 86)
        self.assertEqual(data['scope']['circle_id'], self.circle_a.id)

    def test_stats_excludes_withdrawn_waiting_parked(self):
        self.login(self.user_a)
        names = [p['name'] for p in self.client.get(reverse(STATS)).json()['students']['people']]
        for hidden in ('مفصول_اختبار', 'منتظر_اختبار', 'موقوف_اختبار'):
            self.assertNotIn(hidden, names)

    def test_teacher_with_one_circle_never_sees_others_even_scope_all(self):
        self.login(self.user_a)
        data = self.client.get(reverse(STATS), {'circle': 'all'}).json()
        self.assertEqual(data['students']['summary']['people_total'], 2)
        labels = [s['label'] for s in data['students']['sources']]
        self.assertNotIn('حلقة_ب', labels)
        names = [p['name'] for p in data['students']['people']]
        self.assertNotIn('طالب_ب١', names)

    def test_foreign_circle_scope_forbidden(self):
        self.login(self.user_a)
        self.assertForbidden(self.client.get(reverse(STATS), {'circle': self.circle_b.id}))

    def test_invalid_filters_are_400(self):
        self.login(self.user_a)
        for params in ({'circle': 'abc'},
                       {'from': 'xx'},
                       {'to': '2026-13-45'},
                       {'from': '2026-05-02', 'to': '2026-05-01'}):
            resp = self.client.get(reverse(STATS), params)
            self.assertEqual(resp.status_code, 400, f'{params} → {resp.status_code}')

    def test_all_sorts_work(self):
        self.login(self.user_a)
        for sort in ('absence', 'rate', 'present', 'late', 'excused', 'unrecorded',
                     'name', 'age', 'circle', 'sabr'):
            self.assertOk(self.client.get(reverse(STATS), {'sort': sort}))

    def test_search_and_paging(self):
        self.login(self.user_a)
        one = self.client.get(reverse(STATS), {'q': 'طالب_أ١'}).json()
        self.assertEqual(one['students']['summary']['people_filtered'], 1)
        self.assertEqual([p['name'] for p in one['students']['people']], ['طالب_أ١'])
        page2 = self.client.get(reverse(STATS), {'page': 2})
        self.assertOk(page2)

    def test_date_window_narrows_numbers(self):
        self.login(self.user_a)
        data = self.client.get(reverse(STATS), {
            'from': (self.today - datetime.timedelta(days=1)).isoformat(),
            'to': self.today.isoformat()}).json()
        self.assertEqual(data['period']['days'], 2)
        self.assertEqual(data['students']['summary']['counts']['present'], 2)

    def test_meta_lists_own_circles_and_ranges(self):
        self.login(self.user_a)
        data = self.client.get(reverse(STATS_META)).json()
        self.assertEqual([c['name'] for c in data['circles']], ['حلقة_أ'])
        self.assertEqual(data['default_scope'], self.circle_a.id)
        self.assertTrue(data['sorts'] and data['quick_ranges'])
        self.assertEqual(data['today'], self.today.isoformat())

    def test_admin_meta_lists_all_circles(self):
        self.login(self.admin)
        data = self.client.get(reverse(STATS_META)).json()
        self.assertCountEqual([c['name'] for c in data['circles']], ['حلقة_أ', 'حلقة_ب'])
        self.assertEqual(data['default_scope'], 'all')


class StaffBlockTests(APITestBase):
    def test_teacher_staff_scope_hides_other_circles(self):
        TeacherAttendance.objects.create(teacher=self.teacher_b, circle=self.circle_b,
                                         date=self.today, status='present')
        self.login(self.user_a)
        data = self.client.get(reverse(STATS), {'circle': 'all'}).json()
        labels = [s['label'] for s in data['staff']['sources']] if data['staff'] else []
        self.assertNotIn('حلقة_ب', labels)
