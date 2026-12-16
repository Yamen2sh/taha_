"""اختبار عرض صفوف الهواتف داخل سياق الطلب في صفحات الموقع الثلاث."""
from openpyxl import Workbook
from io import BytesIO
from unittest import mock

from openpyxl import load_workbook

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Circle, Student, Teacher, TeacherAccount


class PhonePageTestBase(TestCase):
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



class PhonePagesTests(PhonePageTestBase):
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


class PhoneLabelFormTests(PhonePageTestBase):
    def _payload(self, **extra):
        data = {
            'name': self.student.name, 'circle': str(self.student.circle_id),
            'birth_date': '', 'phone': '0942123456', 'phone_alt1': '0966666666',
            'phone_alt2': '0933333333', 'notes': 'ملاحظة اختبار',
        }
        data.update(extra)
        return data

    def test_add_and_edit_forms_show_three_empty_free_text_fields(self):
        for url in (reverse('admin_panel'), reverse('edit_student', args=[self.student.pk])):
            with self.subTest(url=url):
                response = self.client.get(url)
                for name in ('phone_label', 'phone_alt1_label', 'phone_alt2_label'):
                    self.assertContains(response, f'name="{name}"')
                self.assertContains(response, 'صفة الرقم الأساسي')
                self.assertContains(response, 'صفة احتياطي ١')
                self.assertContains(response, 'صفة احتياطي ٢')
        response = self.client.get(reverse('edit_student', args=[self.student.pk]))
        self.assertContains(response, 'value="الأب"')
        self.assertContains(response, 'value="الطالب"')

    def test_create_and_edit_save_custom_labels_and_show_them(self):
        payload = self._payload(name='طالب جديد', submit_student='1',
                                phone_label='العم', phone_alt1_label='الجدة',
                                phone_alt2_label='ولي آخر')
        response = self.client.post(reverse('admin_panel'), payload)
        self.assertEqual(response.status_code, 302)
        student = Student.objects.get(name='طالب جديد')
        self.assertEqual([student.phone_label, student.phone_alt1_label, student.phone_alt2_label],
                         ['العم', 'الجدة', 'ولي آخر'])
        payload.update(phone_label='الخال', phone_alt1_label='', phone_alt2_label='أخت الطالب')
        response = self.client.post(reverse('edit_student', args=[student.pk]), payload)
        self.assertEqual(response.status_code, 302)
        student.refresh_from_db()
        self.assertEqual([student.phone_label, student.phone_alt1_label, student.phone_alt2_label],
                         ['الخال', '', 'أخت الطالب'])
        for url in (reverse('student_profile', args=[student.pk]), reverse('phones_page')):
            response = self.client.get(url)
            self.assertContains(response, 'الخال')
            self.assertContains(response, 'أخت الطالب')
            self.assertContains(response, 'الصفة غير محددة')
            self.assertContains(response, 'https://wa.me/963966666666')

    def test_legacy_edit_without_labels_does_not_erase_them(self):
        response = self.client.post(reverse('edit_student', args=[self.student.pk]), self._payload())
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.phone_label, 'الأب')
        self.assertEqual(self.student.phone_alt1_label, 'الطالب')

    def test_blank_labels_do_not_become_family_relationships(self):
        self.student.phone_label = ''
        self.student.phone_alt1_label = ''
        self.student.save()
        entries = self.student.phone_entries()
        self.assertEqual([entry['label'] for entry in entries], ['', ''])
        response = self.client.get(reverse('student_profile', args=[self.student.pk]))
        self.assertContains(response, 'الصفة غير محددة', count=2)
        self.assertNotContains(response, 'مراسلة الأب على واتساب')
        self.assertContains(response, 'https://wa.me/963942123456')



class PhoneExcelTests(PhonePageTestBase):
    headers = [
        'المعرّف', 'اسم الطالب', 'الحلقة', 'الرقم الأساسي', 'رقم احتياطي ١',
        'رقم احتياطي ٢', 'ملاحظات', 'صفة الرقم الأساسي', 'صفة احتياطي ١', 'صفة احتياطي ٢',
    ]

    def workbook(self, url):
        response = self.client.get(reverse(url, args=['xlsx'] if url == 'phones_export' else []))
        self.assertEqual(response.status_code, 200)
        return load_workbook(BytesIO(response.content))

    def upload(self, wb):
        stream = BytesIO()
        wb.save(stream)
        stream.seek(0)
        stream.name = 'phones.xlsx'
        return self.client.post(reverse('phones_page'), {'import_phones': '1', 'file': stream})

    def test_template_and_export_have_requested_columns(self):
        for name in ('phones_template', 'phones_export'):
            with self.subTest(name=name):
                sheet = self.workbook(name).active
                self.assertEqual([c.value for c in sheet[1]], self.headers)
        self.assertEqual(self.workbook('phones_template').active.max_row, 1)
        sheet = self.workbook('phones_export').active
        row = next(row for row in sheet.iter_rows(min_row=2, values_only=True) if row[0] == self.student.pk)
        self.assertEqual(row[6:9], ('ملاحظة اختبار', 'الأب', 'الطالب'))

    def test_update_all_numbers_labels_and_notes(self):
        wb = self.workbook('phones_export')
        row = next(row for row in wb.active.iter_rows(min_row=2) if row[0].value == self.student.pk)
        for index, value in enumerate(['963911111111', '963922222222', '963933333333',
                                       'ملاحظة جديدة', 'الأب', 'الأم', 'الطالب'], start=3):
            row[index].value = value
        self.assertEqual(self.upload(wb).status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual([self.student.phone, self.student.phone_alt1, self.student.phone_alt2],
                         ['963911111111', '963922222222', '963933333333'])
        self.assertEqual([self.student.phone_label, self.student.phone_alt1_label,
                          self.student.phone_alt2_label], ['الأب', 'الأم', 'الطالب'])
        self.assertEqual(self.student.notes, 'ملاحظة جديدة')
        response = self.client.get(reverse('student_profile', args=[self.student.pk]))
        self.assertContains(response, 'https://wa.me/963933333333')
        self.assertContains(response, 'ملاحظة جديدة')

    def test_blank_keeps_value_dash_clears_and_old_seven_column_file_works(self):
        wb = self.workbook('phones_export')
        ws = wb.active
        row = next(row for row in ws.iter_rows(min_row=2) if row[0].value == self.student.pk)
        row[3].value = None
        row[4].value = '-'
        row[6].value = '-'
        ws.delete_cols(8, 3)  # ملف قديم لا يتضمن الصفات
        self.assertEqual(self.upload(wb).status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.phone, '0942123456')
        self.assertEqual(self.student.phone_alt1, '')
        self.assertEqual(self.student.notes, '')
        self.assertEqual(self.student.phone_label, 'الأب')
        self.assertEqual(self.student.phone_alt1_label, 'الطالب')

    def test_import_cannot_update_another_teachers_student(self):
        from . import cache_utils
        teacher = Teacher.objects.create(name='أستاذ الاختبار')
        circle = self.student.circle
        circle.teacher = teacher
        circle.save()
        other_circle = Circle.objects.create(name='حلقة أخرى')
        other = Student.objects.create(name='طالب آخر', circle=other_circle, notes='ملاحظته')
        user = get_user_model().objects.create_user('teacher', password='test-password')
        TeacherAccount.objects.create(user=user, teacher=teacher)
        cache_utils.invalidate_reference()
        self.client.force_login(user)
        # صفحة الأرقام الإدارية مغلقة على الأستاذ؛ يعدّل أرقام طلابه من ملفاتهم
        self.assertEqual(self.client.get(reverse('phones_export', args=['xlsx'])).status_code, 403)
        wb = Workbook()
        wb.active.append(self.headers)
        wb.active.append([other.pk, other.name, other_circle.name, '963911111111', None,
                          None, 'ملاحظة معدلة', 'الأب'])
        self.assertEqual(self.upload(wb).status_code, 403)
        other.refresh_from_db()
        self.assertEqual(other.notes, 'ملاحظته')
        self.assertEqual(other.phone, '')
        self.assertEqual(other.phone_label, '')

    def test_reordered_columns_keep_each_number_and_label_with_its_student(self):
        from openpyxl import Workbook
        other_circle = Circle.objects.create(name='حلقة ثانية')
        other = Student.objects.create(name=self.student.name, circle=other_circle,
                                       phone='0932111111', phone_label='الطالب', notes='ملاحظة الآخر')
        wb = Workbook()
        ws = wb.active
        ws.title = 'أرقام الطلاب'
        ws.append(['ملاحظات', 'صفة احتياطي ١', 'الرقم الأساسي', 'اسم الطالب', 'الحلقة',
                   'صفة الرقم الأساسي', 'المعرّف', 'رقم احتياطي ١'])
        ws.append(['تحديث خاص', 'الطالب', '963942123456', self.student.name,
                   self.student.circle.name, 'الأب', self.student.pk, '963966666666'])
        ws.append(['للآخر فقط', '', '963932111111', other.name, other_circle.name,
                   'الوالدة', other.pk, ''])
        response = self.upload(wb)
        self.assertContains(response, 'تحديث خاص')  # تُحدّث الصفحة بعد الاستيراد مباشرة
        self.student.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.student.phone, self.student.phone_label, self.student.phone_alt1,
                          self.student.phone_alt1_label, self.student.notes),
                         ('963942123456', 'الأب', '963966666666', 'الطالب', 'تحديث خاص'))
        self.assertEqual((other.phone, other.phone_label, other.notes),
                         ('963932111111', 'الوالدة', 'للآخر فقط'))
        page = self.client.get(reverse('phones_page')).content.decode()
        cards = page.split('<article class="ph-card">')
        first = next(card for card in cards if 'تحديث خاص' in card)
        self.assertIn('<span class="ph-lab">الأب</span>\n  <span class="ph-val">0942123456</span>', first)
        self.assertIn('<span class="ph-lab">الطالب</span>\n  <span class="ph-val">0966666666</span>', first)
        self.assertIn('https://wa.me/963942123456', first)
        self.assertIn('https://wa.me/963966666666', first)

    def test_mismatched_id_and_name_never_update_either_student(self):
        from openpyxl import Workbook
        other = Student.objects.create(name='طالب آخر', circle=self.student.circle,
                                       phone='0932111111', phone_label='الطالب')
        wb = Workbook()
        wb.active.append(self.headers)
        wb.active.append([self.student.pk, other.name, self.student.circle.name,
                          '963911111111', '', '', 'خطأ', 'الأم', '', ''])
        wb.active.append([999999, other.name, self.student.circle.name,
                          '963922222222', '', '', 'خطأ آخر', 'الأب', '', ''])
        response = self.upload(wb)
        self.assertContains(response, 'غير متطابقين')
        self.student.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.student.phone, self.student.phone_label, self.student.notes),
                         ('0942123456', 'الأب', 'ملاحظة اختبار'))
        self.assertEqual((other.phone, other.phone_label, other.notes), ('0932111111', 'الطالب', ''))

    def test_backup_export_with_recitation_and_reimport_retains_labels_and_notes(self):
        from .models import Recitation
        Recitation.objects.create(student=self.student, from_page=1, to_page=1)
        response = self.client.get(reverse('send_all_data_telegram') + '?download=1')
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(BytesIO(response.content))
        ws = wb['الطلاب']
        headers = [cell.value for cell in ws[1]]
        row = next(dict(zip(headers, values)) for values in ws.iter_rows(min_row=2, values_only=True)
                   if values[headers.index('المعرّف')] == self.student.pk)
        self.assertEqual(row['اسم الطالب'], self.student.name)
        self.assertEqual((row['رقم الهاتف'], row['صفة الرقم الأساسي']), ('0942123456', 'الأب'))
        self.assertEqual((row['رقم احتياطي ١'], row['صفة احتياطي ١']), ('0966666666', 'الطالب'))
        self.assertEqual(row['ملاحظات'], 'ملاحظة اختبار')
        Student.objects.filter(pk=self.student.pk).update(phone='', phone_label='', phone_alt1='',
                                                          phone_alt1_label='', notes='')
        stream = BytesIO(response.content)
        stream.name = 'backup.xlsx'
        result = self.client.post(reverse('migrate_sqlite_to_postgres'),
                                  {'excel_file': stream, 'mode': 'merge'},
                                  HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(result.status_code, 200, result.content)
        self.student.refresh_from_db()
        self.assertEqual((self.student.phone, self.student.phone_label, self.student.phone_alt1,
                          self.student.phone_alt1_label, self.student.notes),
                         ('0942123456', 'الأب', '0966666666', 'الطالب', 'ملاحظة اختبار'))

    def test_phone_import_accepts_actual_multi_sheet_backup(self):
        response = self.client.get(reverse('send_all_data_telegram') + '?download=1')
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(BytesIO(response.content))
        ws = wb['الطلاب']
        headers = [cell.value for cell in ws[1]]
        row = next(row for row in ws.iter_rows(min_row=2) if row[headers.index('المعرّف')].value == self.student.pk)
        row[headers.index('صفة الرقم الأساسي')].value = 'الوالد'
        row[headers.index('ملاحظات')].value = 'تحديث من النسخة'
        result = self.upload(wb)
        self.assertContains(result, 'تحديث من النسخة')
        self.student.refresh_from_db()
        self.assertEqual((self.student.phone_label, self.student.notes), ('الوالد', 'تحديث من النسخة'))
