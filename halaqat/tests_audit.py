"""اختبارات انحدار لبنود المراجعة: فقدان البيانات والصلاحيات ولوحة الفرز والتسميع."""
import datetime
import re
from io import BytesIO

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from . import quran, sqlite_transfer, teacher_api
from .excel_import import import_workbook
from .models import (Attendance, Circle, Recitation, Sabr, Student, StudentExtraPhone, Teacher,
                     TeacherAccount, TeacherAttendance, Course)
from .whatsapp_utils import wa_number


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser('boss', password='pw-boss-123')
        self.t1 = Teacher.objects.create(name='أ1')
        self.t2 = Teacher.objects.create(name='أ2')
        self.c1 = Circle.objects.create(name='ح1', teacher=self.t1)
        self.c2 = Circle.objects.create(name='ح2', teacher=self.t2)
        self.s1 = Student.objects.create(name='ط1', circle=self.c1)
        self.s2 = Student.objects.create(name='ط2', circle=self.c2)
        self.user = User.objects.create_user('ustad', password='pw-ustad-123')
        self.user.groups.add(Group.objects.get_or_create(name='أستاذ')[0])
        TeacherAccount.objects.create(user=self.user, teacher=self.t1)

    def post(self, url_name, args=(), **data):
        return self.client.post(reverse(url_name, args=args), data, HTTP_X_REQUESTED_WITH='XMLHttpRequest')


class ScopeTests(Base):
    def test_teacher_cannot_touch_other_circle(self):
        self.client.force_login(self.user)
        d = self.today.isoformat()
        self.assertEqual(self.post('save_attendance', [self.c2.id], entity_id=self.s2.id,
                                   status='absent', date=d).status_code, 403)
        self.assertEqual(self.post('sabr_add', [self.s2.id], notes='x').status_code, 403)
        self.assertEqual(self.post('recitation_add', [self.s2.id], from_page=1).status_code, 403)
        sabr = Sabr.objects.create(student=self.s2, date=self.today)
        self.assertEqual(self.post('sabr_delete', [sabr.id]).status_code, 403)
        self.assertEqual(self.post('save_teacher_attendance_general', entity_id=self.t2.id,
                                   status='absent', date=d).status_code, 403)
        for name, arg in (('delete_circle', self.c2.id), ('delete_student', self.s2.id)):
            self.assertEqual(self.post(name, [arg]).status_code, 403)
        self.assertEqual(self.post('save_attendance', [self.c1.id], entity_id=self.s1.id,
                                   status='present', date=d).status_code, 200)

    def test_substitute_only_on_that_day(self):
        self.client.force_login(self.user)
        for day, code in ((self.today - datetime.timedelta(days=1), 403), (self.today, 200)):
            Circle.objects.filter(pk=self.c2.pk).update(substitute_teacher=self.t1, substitute_date=day)
            r = self.post('save_attendance', [self.c2.id], entity_id=self.s2.id,
                          status='present', date=self.today.isoformat())
            self.assertEqual(r.status_code, code)

    def test_deleted_teacher_account_stays_locked(self):
        Circle.objects.filter(teacher=self.t1).update(teacher=None)
        self.t1.delete()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('admin_panel')).status_code, 403)


class BackupTests(Base):
    def setUp(self):
        super().setUp()
        self.gone = Student.objects.create(name='مفصول', circle=self.c1)
        self.gone.withdraw('سفر')
        self.wait = Student.objects.create(name='منتظر', waiting_since=timezone.now())
        self.parked = Student.objects.create(name='موقوف', parked_at=timezone.now())
        for s in (self.gone, self.wait, self.parked):
            Attendance.objects.create(student=s, date=self.today, status='present')
        StudentExtraPhone.objects.create(student=self.s1, number='0942000000', label='عم')

    def check(self):
        names = lambda qs: set(qs.values_list('name', flat=True))
        self.assertEqual(names(Student.objects.all()), {'ط1', 'ط2', 'مفصول', 'منتظر', 'موقوف'})
        gone = Student.objects.get(name='مفصول')
        self.assertEqual((gone.withdrawn_reason, gone.withdrawn_at is not None), ('سفر', True))
        self.assertIsNotNone(Student.objects.get(name='منتظر').waiting_since)
        self.assertIsNotNone(Student.objects.get(name='موقوف').parked_at)
        self.assertEqual(Attendance.objects.count(), 3)
        self.assertEqual(StudentExtraPhone.objects.count(), 1)
        self.assertEqual(TeacherAccount.objects.get(user=self.user).teacher.name, 'أ1')

    def test_excel_replace_round_trip(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse('send_all_data_telegram') + '?download=1')
        import_workbook(load_workbook(BytesIO(r.content)), mode='replace')
        self.check()

    def test_old_file_cannot_wipe_withdrawn(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse('send_all_data_telegram') + '?download=1')
        wb = load_workbook(BytesIO(r.content))
        wb['الطلاب'].delete_cols(15, 5)
        with self.assertRaises(ValueError):
            import_workbook(wb, mode='replace')
        self.assertEqual(Student.objects.count(), 5)

    def test_sqlite_round_trip(self):
        path = sqlite_transfer.temp_backup_path()
        sqlite_transfer.export_to_file(path)
        sqlite_transfer.import_from_file(path)
        self.check()
        self.assertEqual(Student.objects.get(pk=self.s1.pk).phone_order, [])


class BoardTests(Base):
    def test_waiting_and_container_moves(self):
        self.client.force_login(self.admin)
        r = self.post('sort_students_add', kind='student', name='جديد', circle_id='waiting')
        self.assertEqual(r.status_code, 200)
        sid = r.json()['student']['id']
        self.assertEqual(self.post('sort_students_move', student_id=sid, circle_id='park').status_code, 200)
        self.assertEqual(self.post('sort_students_move', student_id=sid, circle_id=self.c1.id).status_code, 200)
        self.assertIn(sid, self.c1.current_students().values_list('id', flat=True))

    def test_assigning_waiting_student_clears_flag(self):
        s = Student.objects.create(name='و', waiting_since=timezone.now())
        s.circle = self.c1
        s.save()
        self.assertIsNone(Student.objects.get(pk=s.pk).waiting_since)

    def test_deleted_circle_keeps_profile_and_backup_working(self):
        TeacherAttendance.objects.create(teacher=self.t1, circle=self.c1, date=self.today)
        self.client.force_login(self.admin)
        self.post('delete_circle', [self.c1.id])
        self.assertEqual(self.client.get(reverse('teacher_profile', args=[self.t1.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse('send_all_data_telegram') + '?download=1').status_code, 200)


class RecitationTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def add(self, **data):
        return self.post('recitation_add', [self.s1.id], **data)

    def test_surah_mode_shared_page_and_after_nas(self):
        for surah in (114, 113, 112, 111):
            page = quran.surah_pages(surah)[0]
            r = self.add(mode='surah', surah=surah, from_page=page, to_page=page)
            self.assertEqual(r.status_code, 200, (surah, r.content))
        self.assertEqual(self.add(mode='surah', surah=114, from_page=604).status_code, 400)

    def test_resend_is_duplicate(self):
        for _ in range(2):
            self.assertEqual(self.add(from_page=1, client_uid='abc').status_code, 200)
        self.assertEqual(Recitation.objects.count(), 1)

    def test_edit_keeps_role_and_syncs_partner(self):
        third = Student.objects.create(name='ط3', circle=self.c1)
        self.add(from_page=1, partner_id=third.id)
        twin = Recitation.objects.get(student=third)
        self.post('recitation_update', [twin.id], from_page=1, to_page=2, partner_id=self.s1.id)
        twin.refresh_from_db()
        self.assertEqual(twin.partner_role, 'listener')
        rec = Recitation.objects.get(student=self.s1)
        self.assertEqual(rec.to_page, 2)
        self.post('recitation_update', [rec.id], from_page=1, partner_id=self.s2.id)
        self.assertFalse(Recitation.objects.filter(student=third).exists())
        self.assertEqual(Recitation.objects.get(student=self.s2).partner_id, self.s1.id)
        self.post('recitation_update', [rec.id], from_page=1)          # بلا الحقل: يبقى الزميل
        self.assertEqual(Recitation.objects.get(pk=rec.pk).partner_name, 'ط2')


class MiscTests(Base):
    def test_arabic_digits(self):
        self.assertEqual(wa_number('٠٩٤٢١٢٣٤٥٦'), '963942123456')

    def test_token_dies_with_password(self):
        token = teacher_api.make_token(self.user.id)
        self.assertEqual(teacher_api.read_token(token), self.user.id)
        self.user.set_password('another-pw-123')
        self.user.save()
        self.assertIsNone(teacher_api.read_token(token))

    def test_login_is_throttled(self):
        for _ in range(10):
            self.client.post(reverse('login'), {'username': 'boss', 'password': 'bad'})
        r = self.client.post(reverse('login'), {'username': 'boss', 'password': 'pw-boss-123'})
        self.assertEqual(r.status_code, 429)

    def test_app_stats_months_and_ayahs(self):
        Recitation.objects.create(student=self.s1, date=self.today, from_page=1, to_page=1,
                                  from_surah=1, from_ayah=1, to_surah=1, to_ayah=7)
        token = teacher_api.make_token(self.user.id)
        r = self.client.get(reverse('teacher_app_stats') + '?from=2026-09-01&to=2026-12-01',
                            HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual([m['month'] for m in r.json()['monthly']],
                         ['2026-09', '2026-10', '2026-11', '2026-12'])
        r = self.client.get(reverse('teacher_app_stats') + f'?from={self.today}&to={self.today}',
                            HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(next(x for x in r.json()['students'] if x['id'] == self.s1.id)['ayahs'], 7)


class ReadScopeTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def text(self, url):
        r = self.client.get(url)
        return r.status_code, r.content.decode('utf-8-sig', 'ignore')

    def test_search_and_index_only_own_students(self):
        code, body = self.text(reverse('students_index'))
        self.assertEqual(code, 200)
        self.assertIn('ط1', body)
        self.assertNotIn('ط2', body)
        r = self.client.get(reverse('search_students') + '?q=ط')
        self.assertEqual([x['id'] for x in r.json()['results']], [self.s1.id])

    def test_other_and_unassigned_students_are_closed(self):
        loose = Student.objects.create(name='بلا', waiting_since=timezone.now())
        for student in (self.s2, loose):
            self.assertEqual(self.client.get(reverse('student_quick_stats', args=[student.id])).status_code, 403)
            self.assertEqual(self.client.get(reverse('student_profile', args=[student.id])).status_code, 302)
        self.assertEqual(self.client.get(reverse('student_profile', args=[self.s1.id])).status_code, 200)

    def test_only_own_courses(self):
        mine = Course.objects.create(name='دورتي')
        mine.teachers.add(self.t1)
        other = Course.objects.create(name='دورة غيري')
        other.students.add(self.s2)
        self.assertEqual(self.client.get(reverse('course_detail', args=[mine.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse('course_detail', args=[other.id])).status_code, 404)
        self.assertEqual(self.post('save_course_attendance', [other.id], entity_id=self.s2.id,
                                   status='present', date=self.today.isoformat()).status_code, 404)
        for url in (reverse('courses_list'), reverse('export_course_attendance_csv')):
            body = self.text(url)[1]
            self.assertNotIn('دورة غيري', body)


class TeacherAllowListTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_closed_pages(self):
        for name, args in (('teachers_list', []), ('teacher_profile', [self.t2.id]), ('phones_page', []),
                           ('phones_export', ['xlsx']), ('phones_template', []), ('swagger_ui', []),
                           ('openapi_schema', []), ('admin_panel', []), ('stats_assistant', []), ('stats_assistant_failures', []),
                           ('developer_page', []), ('send_all_data_telegram', []), ('sort_students', [])):
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 403, name)
        self.assertIn(self.client.get('/admin/').status_code, (403, 404))

    def test_sabr_is_view_only(self):
        sabr = Sabr.objects.create(student=self.s1, date=self.today)
        self.assertEqual(self.client.get(reverse('sabr_student_info', args=[self.s1.id])).status_code, 200)
        self.assertNotIn('id="sb-add"', self.client.get(reverse('sabr_page')).content.decode())
        for name, pk in (('sabr_add', self.s1.id), ('sabr_update', sabr.id), ('sabr_delete', sabr.id)):
            self.assertEqual(self.post(name, [pk]).status_code, 403, name)
        self.assertEqual(Sabr.objects.count(), 1)

    def test_no_dead_links_on_teacher_pages(self):
        """كل رابط يظهر للأستاذ يجب أن يفتح له."""
        course = Course.objects.create(name='دورة')
        course.teachers.add(self.t1, self.t2)
        course.students.add(self.s1)
        TeacherAttendance.objects.create(teacher=self.t1, circle=self.c1, date=self.today, status='present')
        Attendance.objects.create(student=self.s1, date=self.today, status='absent')
        seen, todo = set(), [reverse('home')]
        while todo:
            url = todo.pop()
            if url in seen:
                continue
            seen.add(url)
            r = self.client.get(url)
            self.assertLess(r.status_code, 400, url)
            if 'text/html' not in r.get('Content-Type', ''):
                continue
            html = re.sub(r'<script.*?</script>', '', r.content.decode(), flags=re.S)
            for link in re.findall(r'href=["\'](/[^"\'#]*)', html):
                if not link.startswith('/static/') and 'manifest' not in link:
                    todo.append(link.replace('&amp;', '&'))
        self.assertIn(reverse('teacher_profile', args=[self.t1.id]), seen)
