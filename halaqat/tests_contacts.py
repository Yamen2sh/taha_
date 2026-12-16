from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import TestCase
from django.urls import reverse

from .models import Circle, Student, StudentExtraPhone, Teacher, TeacherAccount


class StudentContactTests(TestCase):
    def setUp(self):
        caches['default'].clear()
        caches['memory'].clear()
        self.patcher = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.user = get_user_model().objects.create_superuser('contact_admin', password='password')
        self.client.force_login(self.user)
        self.circle = Circle.objects.create(name='حلقة')
        self.student = Student.objects.create(name='أحمد', circle=self.circle,
            phone='0942123456', phone_label='الأب', phone_alt1='0966666666', phone_alt1_label='الطالب')
        self.url = reverse('student_contacts', args=[self.student.pk])

    def preview(self, **data):
        response = self.client.post(self.url, {'preview': '1', **data})
        self.assertEqual(response.status_code, 200, response.content)
        return response.context['token']

    def confirm(self, token):
        with mock.patch('halaqat.views.queue_telegram_line') as notify:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.url, {'confirm': '1', 'token': token})
        return response, notify

    def test_add_extra_as_primary_move_then_delete_with_confirmation_and_notification(self):
        token = self.preview(action='add', number='963933333333', label='العم', priority='1')
        self.assertEqual(StudentExtraPhone.objects.count(), 0)  # المعاينة لا تحفظ
        response, notify = self.confirm(token)
        self.assertEqual(response.status_code, 302)
        notify.assert_called_once()
        self.assertIn('أحمد', notify.call_args.args[0])
        self.assertIn('963933333333', notify.call_args.args[0])
        self.student.refresh_from_db()
        self.assertEqual(self.student.phones(), ['963933333333', '0942123456', '0966666666'])
        extra = StudentExtraPhone.objects.get()
        entries = self.student.phone_entries()
        self.assertEqual(entries[0]['label'], 'العم')
        token = self.preview(action='move', key='alt1', priority='1')
        self.confirm(token)
        self.student.refresh_from_db()
        self.assertEqual(self.student.phones()[0], '0966666666')
        token = self.preview(action='delete', key=f'extra:{extra.pk}')
        _, notify = self.confirm(token)
        notify.assert_called_once()
        self.assertFalse(StudentExtraPhone.objects.exists())
        self.student.refresh_from_db()
        self.assertEqual(self.student.phones(), ['0966666666', '0942123456'])

    def test_delete_old_phone_and_replay_is_rejected(self):
        token = self.preview(action='delete', key='primary')
        _, notify = self.confirm(token)
        notify.assert_called_once()
        self.student.refresh_from_db()
        self.assertEqual(self.student.phone, '')
        self.assertEqual(self.student.phone_label, '')
        _, notify = self.confirm(token)
        notify.assert_not_called()
        self.student.refresh_from_db()
        self.assertEqual(self.student.phone_alt1, '0966666666')

    def test_preview_expired_if_data_changes_before_confirmation(self):
        token = self.preview(action='delete', key='primary')
        self.student.phone_label = 'العم'
        self.student.save()
        _, notify = self.confirm(token)
        notify.assert_not_called()
        self.student.refresh_from_db()
        self.assertEqual(self.student.phone, '0942123456')

    def test_duplicate_number_and_invalid_input_are_not_added(self):
        for number in ('0942123456', 'abc', ''):
            self.client.post(self.url, {'preview': '1', 'action': 'add', 'number': number,
                                        'label': 'أب', 'priority': '1'})
        self.assertEqual(StudentExtraPhone.objects.count(), 0)

    def test_other_teacher_cannot_change_phone(self):
        teacher = Teacher.objects.create(name='أستاذ')
        teacher.circle = Circle.objects.create(name='حلقة أخرى', teacher=teacher)
        user = get_user_model().objects.create_user('teacher', password='password')
        TeacherAccount.objects.create(user=user, teacher=teacher)
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'preview': '1', 'action': 'delete', 'key': 'primary'}).status_code, 403)

    def test_phone_export_and_reimport_preserve_all_numbers_and_order(self):
        from io import BytesIO
        from openpyxl import load_workbook
        extra = StudentExtraPhone.objects.create(student=self.student, number='0933333333', label='العم')
        extra2 = StudentExtraPhone.objects.create(student=self.student, number='0955555555', label='الخالة')
        self.student.phone_order = [f'extra:{extra.pk}', 'alt1', 'primary', f'extra:{extra2.pk}']
        self.student.save()
        response = self.client.get(reverse('phones_export', args=['xlsx']))
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(BytesIO(response.content))
        self.assertIn('أرقام التواصل', wb.sheetnames)
        ws = wb['أرقام التواصل']
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        self.assertEqual([r[4] for r in rows], ['0933333333', '0966666666', '0942123456', '0955555555'])
        # عدّل الرقم الإضافي وأولويته من الورقة دون المساس بالخانات القديمة.
        for row in ws.iter_rows(min_row=2):
            if row[3].value == f'extra:{extra.pk}':
                row[4].value = '0933444555'
                row[6].value = 2
            elif row[3].value == 'alt1':
                row[6].value = 1
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = 'contacts.xlsx'
        response = self.client.post(reverse('phones_page'), {'import_phones': '1', 'file': buf})
        self.assertEqual(response.status_code, 200)
        extra.refresh_from_db()
        self.student.refresh_from_db()
        self.assertEqual(extra.number, '0933444555')
        self.assertEqual(self.student.phones(), ['0966666666', '0933444555', '0942123456', '0955555555'])
        self.assertEqual(self.student.notes, '')

    def test_backup_restores_additional_numbers_and_primary_order(self):
        from io import BytesIO
        from openpyxl import load_workbook
        extra = StudentExtraPhone.objects.create(student=self.student, number='0933333333', label='العم')
        self.student.phone_order = [f'extra:{extra.pk}', 'primary', 'alt1']
        self.student.notes = 'ملاحظة محفوظة'
        self.student.save()
        response = self.client.get(reverse('send_all_data_telegram') + '?download=1')
        self.assertEqual(response.status_code, 200)
        backup = response.content
        wb = load_workbook(BytesIO(backup))
        self.assertIn('أرقام التواصل', wb.sheetnames)
        extra.delete()
        self.student.phone_order = []
        self.student.save()
        stream = BytesIO(backup)
        stream.name = 'backup.xlsx'
        result = self.client.post(reverse('migrate_sqlite_to_postgres'),
                                  {'excel_file': stream, 'mode': 'merge'},
                                  HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(result.status_code, 200, result.content)
        self.student.refresh_from_db()
        self.assertEqual(self.student.phones(), ['0933333333', '0942123456', '0966666666'])
        self.assertEqual(self.student.phone_entries()[0]['label'], 'العم')
        self.assertEqual(self.student.notes, 'ملاحظة محفوظة')

    def test_excel_wrong_extra_key_rolls_back_and_does_not_modify_other_student(self):
        from io import BytesIO
        from openpyxl import load_workbook
        other = Student.objects.create(name='محمود', circle=self.circle, phone='0933333333')
        foreign = StudentExtraPhone.objects.create(student=other, number='0955555555', label='أب')
        response = self.client.get(reverse('phones_export', args=['xlsx']))
        wb = load_workbook(BytesIO(response.content))
        ws = wb['أرقام التواصل']
        ws.append([self.student.pk, self.student.name, self.circle.name,
                   f'extra:{foreign.pk}', '0933222111', 'خطأ', 3])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = 'contacts.xlsx'
        self.client.post(reverse('phones_page'), {'import_phones': '1', 'file': buf})
        foreign.refresh_from_db()
        self.assertEqual((foreign.number, foreign.label), ('0955555555', 'أب'))
        self.assertEqual(self.student.extra_phones.count(), 0)

    def test_full_export_includes_extra_phones_even_for_waiting_students(self):
        from .full_export import build_full_export_workbook
        waiting = Student.objects.create(name='منتظر', circle=None)
        extra = StudentExtraPhone.objects.create(student=waiting, number='0933333333', label='الأم')
        waiting.phone_order = [f'extra:{extra.pk}']
        waiting.save()
        wb = build_full_export_workbook()
        rows = list(wb['أرقام التواصل'].iter_rows(min_row=2, values_only=True))
        self.assertIn((waiting.pk, 'منتظر', '', f'extra:{extra.pk}', '0933333333', 'الأم', 1), rows)

    def test_edit_extra_and_legacy_phone_requires_confirmation(self):
        extra = StudentExtraPhone.objects.create(student=self.student, number='0933333333', label='عم')
        token = self.preview(action='edit', key=f'extra:{extra.pk}', number='963933444555', label='الخالة')
        extra.refresh_from_db()
        self.assertEqual(extra.number, '0933333333')
        _, notify = self.confirm(token)
        notify.assert_called_once()
        extra.refresh_from_db()
        self.assertEqual((extra.number, extra.label), ('963933444555', 'الخالة'))
        token = self.preview(action='edit', key='primary', number='0944555666', label='الأم')
        self.confirm(token)
        self.student.refresh_from_db()
        self.assertEqual((self.student.phone, self.student.phone_label), ('0944555666', 'الأم'))

    def test_student_admin_has_contact_modal_link_for_each_student(self):
        response = self.client.get(reverse('admin_panel'))
        self.assertContains(response, f'href="{self.url}" class="edit-link" data-contact-modal')
        self.assertContains(response, 'الأرقام والأولوية')

    def test_contact_modal_flow_add_preview_confirm_and_delete(self):
        token = self.preview(action='add', number='963944555666', label='الأم', priority='1')
        self.assertContains(self.client.get(self.url), 'أرقام أحمد')
        self.confirm(token)
        self.student.refresh_from_db()
        extra = StudentExtraPhone.objects.get(student=self.student)
        self.assertEqual(self.student.phones()[0], '963944555666')
        token = self.preview(action='delete', key=f'extra:{extra.pk}')
        self.assertTrue(StudentExtraPhone.objects.filter(pk=extra.pk).exists())
        self.confirm(token)
        self.assertFalse(StudentExtraPhone.objects.filter(pk=extra.pk).exists())
