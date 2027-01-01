"""السرد مع طالب آخر: سجل «المُسرَد له» للعرض فقط ولا يُحتسب تسميعاً لصاحبه."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from . import cache_utils
from .models import Circle, Recitation, Student, Teacher


class PartnerRecitationTests(TestCase):
    def setUp(self):
        cache_utils.invalidate_all()
        self.admin = User.objects.create_superuser('admin', 'a@a.a', 'pw')
        self.client.force_login(self.admin)
        t = Teacher.objects.create(name='أستاذ')
        self.c1 = Circle.objects.create(name='ح1', teacher=t)
        self.c2 = Circle.objects.create(name='ح2')
        self.ahmad = Student.objects.create(name='أحمد', circle=self.c1)
        self.khalid = Student.objects.create(name='خالد', circle=self.c2)

    def _add(self, **extra):
        data = {'kind': 'review', 'mode': 'pages', 'from_page': '1', 'to_page': '3',
                'date': timezone.localdate().isoformat(), 'partner_id': str(self.khalid.id)}
        data.update(extra)
        return self.client.post(f'/recitation/student/{self.ahmad.id}/add/', data)

    def test_pair_is_recorded_for_both_students(self):
        r = self._add()
        self.assertEqual(r.status_code, 200, r.content)
        mine = self.ahmad.recitations.get()
        twin = self.khalid.recitations.get()
        self.assertEqual((mine.partner_role, twin.partner_role), ('reciter', 'listener'))
        self.assertEqual(twin.partner_id, self.ahmad.id)

    def test_listener_record_does_not_count_as_his_progress(self):
        self._add()
        cache_utils.invalidate_all()
        self.khalid.refresh_from_db()
        self.assertIsNone(self.khalid.last_recitation())
        self.assertIsNone(self.khalid.last_recited_page)
        self.assertIsNone(self.ahmad.last_recited_page)          # المراجعة لا تُقدّم الحفظ
        # خالد يستطيع تسجيل حفظه الحقيقي من الصفحة 1 رغم أنه استمع لصفحات 1-3
        r = self.client.post(f'/recitation/student/{self.khalid.id}/add/', {
            'kind': 'new', 'mode': 'pages', 'from_page': '1', 'to_page': '1',
            'date': timezone.localdate().isoformat()})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(self.khalid.recitations.filter(partner_role='').exists())
        # ولا يظهر في فهرس البحث أن آخر صفحة له هي 3
        rows = {row[0]: row for row in cache_utils.students_search_rows()}
        self.assertEqual(rows[self.khalid.id][4], 1)

    def test_listener_record_still_visible_in_history(self):
        self._add()
        r = self.client.get(f'/recitation/student/{self.khalid.id}/')
        self.assertEqual(r.status_code, 200)
        items = r.json().get('items') or r.json().get('history') or []
        self.assertTrue(any(i.get('partner_role') == 'listener' for i in items), r.json().keys())


class FractionAndNoRepeatTests(TestCase):
    """ربع/نصف/ثلاثة أرباع صفحة، ومنع تكرار الحفظ الجديد."""

    def setUp(self):
        cache_utils.invalidate_all()
        self.client.force_login(User.objects.create_superuser('adm', 'a@a.a', 'pw'))
        self.s = Student.objects.create(name='سالم', circle=Circle.objects.create(name='ح'))

    def add(self, from_page, to_page=None, **extra):
        data = {'kind': 'new', 'mode': 'pages', 'from_page': str(from_page),
                'to_page': str(to_page or from_page), 'date': timezone.localdate().isoformat()}
        data.update({k: str(v) for k, v in extra.items()})
        return self.client.post(f'/recitation/student/{self.s.id}/add/', data)

    def test_full_page_cannot_be_repeated_as_new(self):
        self.assertEqual(self.add(50).status_code, 200)
        r = self.add(50)
        self.assertEqual(r.status_code, 400)
        self.assertIn('الحفظ الجديد يبدأ بعد', r.json()['error'])
        self.assertEqual(self.add(49, 50).status_code, 400)
        self.assertEqual(self.add(52).status_code, 400)          # تخطّي صفحة
        self.assertEqual(self.add(51).status_code, 200)

    def test_review_of_same_page_is_still_allowed(self):
        self.add(50)
        r = self.add(50, kind='review')
        self.assertEqual(r.status_code, 200, r.content)

    def test_half_page_must_be_completed_before_moving_on(self):
        self.assertEqual(self.add(50, fraction=2).status_code, 200)       # نصف الصفحة 50
        r = self.add(51)
        self.assertEqual(r.status_code, 400)
        self.assertIn('أكمل الصفحة 50', r.json()['error'])
        self.assertEqual(self.add(50).status_code, 400)                    # كاملة لا تصحّ: نصفها محفوظ
        self.assertEqual(self.add(50, fraction=3).status_code, 400)        # أكثر من المتبقي
        self.assertEqual(self.add(50, fraction=2).status_code, 200)        # الباقي بالضبط
        self.assertEqual(self.add(51).status_code, 200)                    # الآن يُسمح بالتالية

    def test_quarter_steps_accumulate(self):
        self.assertEqual(self.add(10, fraction=1).status_code, 200)
        self.assertEqual(self.add(10, fraction=1).status_code, 200)
        self.assertEqual(self.add(10, fraction=3).status_code, 400)        # بقي نصف فقط
        self.assertEqual(self.add(10, fraction=2).status_code, 200)        # 1+1+2 = صفحة كاملة
        self.assertEqual(self.add(11).status_code, 200)

    def test_fraction_only_for_single_page(self):
        r = self.add(10, 12, fraction=2)
        self.assertEqual(r.status_code, 400)
        self.assertIn('صفحة واحدة', r.json()['error'])
        self.assertEqual(self.add(10, fraction=7).status_code, 400)

    def test_fraction_is_shown_in_history_and_amount(self):
        self.add(10, fraction=2)
        info = self.client.get(f'/recitation/student/{self.s.id}/').json()
        item = info['history'][0]
        self.assertEqual((item['fraction'], item['pages']), (2, 0.5))
        self.assertIn('نصف صفحة', item['range'])
        self.assertEqual(info['new_partial']['remaining'], 2)


class ProfileSummaryTests(TestCase):
    """ملف الطالب: الإحصاءات والنسب تُحسب من سجلاته المحمّلة وتطابق Student.attendance_rate."""

    def setUp(self):
        cache_utils.invalidate_all()
        self.client.force_login(User.objects.create_superuser('adm', 'a@a.a', 'pw'))
        c = Circle.objects.create(name='ح', teacher=Teacher.objects.create(name='أ'))
        self.a = Student.objects.create(name='أحمد', circle=c)
        self.k = Student.objects.create(name='خالد', circle=c)
        from .models import Attendance
        today = timezone.localdate()
        pattern = ['present', 'late', 'absent', 'excused', 'present', 'absent'] * 20     # 120 يوماً
        for i, st in enumerate(pattern):
            Attendance.objects.create(student=self.a, date=today - datetime.timedelta(days=i), status=st)

    def test_counts_and_rates_match_the_model_methods(self):
        r = self.client.get(f'/students/{self.a.id}/profile/')
        ctx = r.context
        self.assertEqual(ctx['stats'], {'present': 40, 'late': 20, 'excused': 20, 'absent': 40, 'total': 120})
        self.assertEqual(ctx['rate_30'], self.a.attendance_rate(30))
        self.assertEqual(ctx['rate_90'], self.a.attendance_rate(90))
        self.assertEqual(ctx['page_obj'].paginator.count, 120)
        self.assertEqual(len(ctx['page_obj']), 30)

    def test_student_without_records_has_no_rate(self):
        ctx = self.client.get(f'/students/{self.k.id}/profile/').context
        self.assertEqual((ctx['rate_30'], ctx['rate_90'], ctx['stats']['total']), (None, None, 0))

    def test_listener_record_is_shown_but_not_counted(self):
        d = timezone.localdate().isoformat()
        self.client.post(f'/recitation/student/{self.a.id}/add/', {
            'kind': 'review', 'mode': 'pages', 'from_page': '5', 'to_page': '6', 'date': d, 'partner_id': str(self.k.id)})
        mine = self.client.get(f'/students/{self.a.id}/profile/').context['recitation']
        his = self.client.get(f'/students/{self.k.id}/profile/').context['recitation']
        self.assertEqual((mine['count'], mine['pages']), (1, 2))
        self.assertEqual((his['count'], his['pages'], len(his['items'])), (0, 0, 1))
        self.assertIsNone(his['days_since_last'])
