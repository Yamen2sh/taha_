import datetime
import json
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import cache_utils, sqlite_transfer, student_notes, teacher_api
from .excel_import import import_workbook
from .models import StudentNote
from .tests_permissions import make_users


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class StudentNotesTests(TestCase):
    def setUp(self):
        for name in ('default', 'memory'):
            caches[name].clear()
        p = mock.patch('halaqat.cache_utils.warm_cache_async', return_value=False)
        p.start(); self.addCleanup(p.stop)
        self.u = make_users()
        cache_utils.invalidate_reference()

    def api(self, who, method, path, data=None):
        headers = {'HTTP_AUTHORIZATION': 'Bearer ' + teacher_api.make_token(self.u[who].pk)}
        url = '/api/app/v1/student-notes/' + path
        if method == 'GET':
            return self.client.get(url, data or {}, **headers)
        return self.client.post(url, json.dumps(data or {}), content_type='application/json', **headers)

    def make_note(self, who='teacher', student='s1', text='ملاحظة'):
        return student_notes.create_note(self.u[who], self.u[student], text)

    def test_home_table_sorted_by_created_at_scope_and_escaped(self):
        older = self.make_note(text='<script>قديم</script>')
        newer = self.make_note('admin', text='أحدث')
        other = self.make_note('admin', 's2', 'سري لحلقة أخرى')
        student_notes.update_note(self.u['admin'], older, '<script>قديم</script>')
        self.client.force_login(self.u['teacher'])
        r = self.client.get(reverse('home'))
        self.assertEqual([n.pk for n in r.context['notes_page']], [newer.pk, older.pk])
        self.assertContains(r, '&lt;script&gt;قديم&lt;/script&gt;', html=False)
        self.assertNotContains(r, 'سري لحلقة أخرى')
        self.assertContains(r, reverse('student_note_update', args=[older.pk]))
        self.assertNotContains(r, reverse('student_note_update', args=[newer.pk]))
        self.client.force_login(self.u['admin'])
        r = self.client.get(reverse('home'))
        self.assertEqual([n.pk for n in r.context['notes_page']], [other.pk, newer.pk, older.pk])

    def test_web_crud_checks_scope_ownership_and_creation_date(self):
        self.client.force_login(self.u['teacher'])
        add = reverse('student_note_add')
        self.assertEqual(self.client.post(add, {'student_id': self.u['s2'].pk, 'text': 'لا'}).status_code, 404)
        self.assertEqual(self.client.post(add, {'student_id': self.u['s1'].pk, 'text': '   '}).status_code, 302)
        self.assertEqual(StudentNote.objects.count(), 0)
        self.assertEqual(self.client.post(add, {'student_id': self.u['s1'].pk, 'text': ' الأولى '}).status_code, 302)
        own = StudentNote.objects.get()
        created = own.created_at
        other = self.make_note('admin', text='إدارة')
        self.assertEqual(self.client.post(reverse('student_note_update', args=[other.pk]), {'text': 'لا'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('student_note_delete', args=[other.pk])).status_code, 403)
        self.client.force_login(self.u['admin'])
        self.client.post(reverse('student_note_update', args=[own.pk]), {'text': 'تعديل الإدارة'})
        own.refresh_from_db()
        self.assertEqual((own.created_by, own.editor_username, own.created_at), (self.u['teacher'], 'adm', created))
        self.client.force_login(self.u['teacher'])
        self.assertEqual(self.client.post(reverse('student_note_update', args=[own.pk]), {'text': 'عاد الأستاذ'}).status_code, 302)
        own.refresh_from_db()
        self.assertEqual((own.text, own.editor_username, own.created_at), ('عاد الأستاذ', 'tch', created))
        self.assertEqual(self.client.post(reverse('student_note_delete', args=[own.pk])).status_code, 302)
        self.assertFalse(StudentNote.objects.filter(pk=own.pk).exists())

    def test_api_scope_ownership_validation_and_methods(self):
        self.assertEqual(self.client.get('/api/app/v1/student-notes/').status_code, 401)
        self.assertEqual(self.api('viewer', 'GET', '').status_code, 403)
        self.assertEqual(self.api('viewer', 'POST', 'add/', {'student_id': self.u['s1'].pk, 'text': 'x'}).status_code, 403)
        for text in ('', '  ', 'x' * 4001, ['bad']):
            self.assertEqual(self.api('teacher', 'POST', 'add/', {'student_id': self.u['s1'].pk, 'text': text}).status_code, 400)
        self.assertEqual(self.api('teacher', 'POST', 'add/', {'student_id': self.u['s2'].pk, 'text': 'x'}).status_code, 404)
        r = self.api('teacher', 'POST', 'add/', {'student_id': self.u['s1'].pk, 'text': 'ملاحظة'})
        self.assertEqual(r.status_code, 200)
        note = StudentNote.objects.get()
        timestamp = note.created_at
        self.assertEqual(r.json()['note']['edited_by'], 'tch')
        admin_note = self.make_note('admin', text='آخر')
        self.assertEqual(self.api('teacher', 'POST', f'{admin_note.pk}/delete/').status_code, 403)
        self.assertEqual(self.api('teacher_sabr', 'POST', f'{note.pk}/update/', {'text': 'تجاوز'}).status_code, 404)
        self.assertEqual(self.api('admin', 'POST', f'{note.pk}/update/', {'text': 'من المدير'}).status_code, 200)
        note.refresh_from_db()
        self.assertEqual((note.created_at, note.created_by, note.editor_username), (timestamp, self.u['teacher'], 'adm'))
        self.assertEqual(self.api('teacher', 'GET', '').json()['notes'][0]['id'], admin_note.pk)
        self.assertEqual(self.api('teacher', 'POST', f'{note.pk}/delete/').status_code, 200)
        self.assertEqual(self.api('admin', 'POST', f'{note.pk}/delete/').status_code, 404)
        self.assertEqual(self.client.get('/api/app/v1/student-notes/add/', HTTP_AUTHORIZATION='Bearer ' + teacher_api.make_token(self.u['admin'].pk)).status_code, 405)

    def test_substitute_scope_is_only_today_and_follows_student(self):
        circle = self.u['c2']
        circle.substitute_teacher = self.u['teacher'].teacher_account.teacher
        circle.substitute_date = timezone.localdate()
        circle.save()
        self.assertEqual(self.api('teacher', 'POST', 'add/', {'student_id': self.u['s2'].pk, 'text': 'بديل'}).status_code, 200)
        note = StudentNote.objects.get()
        self.assertEqual(len(self.api('teacher', 'GET', '').json()['notes']), 1)
        circle.substitute_date -= datetime.timedelta(days=1)
        circle.save()
        self.assertEqual(self.api('teacher', 'GET', '').json()['notes'], [])
        self.assertEqual(self.api('teacher', 'POST', f'{note.pk}/delete/').status_code, 404)

    def test_pagination_and_student_filter(self):
        for i in range(27):
            self.make_note(text=str(i))
        self.make_note('admin', 's2', 'other')
        first = self.api('teacher', 'GET', '').json()
        self.assertEqual((first['total'], len(first['notes']), first['pages']), (27, 25, 2))
        self.assertEqual(len(self.api('teacher', 'GET', '', {'page': 2}).json()['notes']), 2)
        self.assertEqual(self.api('admin', 'GET', '', {'student_id': self.u['s2'].pk}).json()['total'], 1)
        self.client.force_login(self.u['teacher'])
        self.assertEqual(self.client.get(reverse('home'), {'notes_page': 2}).context['notes_page'].number, 2)

    def test_csrf_is_required_for_web_writes(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.u['admin'])
        self.assertEqual(client.post(reverse('student_note_add'), {'student_id': self.u['s1'].pk, 'text': 'x'}).status_code, 403)
        self.assertFalse(StudentNote.objects.exists())

    def test_sqlite_backup_preserves_notes_and_mismatched_accounts_are_detached(self):
        note = self.make_note()
        path = sqlite_transfer.temp_backup_path()
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        sqlite_transfer.export_to_file(path)
        # محاكاة حساب آخر يحمل المعرّف ذاته على قاعدة الوجهة.
        self.u['teacher'].username = 'different'
        self.u['teacher'].save(update_fields=['username'])
        sqlite_transfer.import_from_file(path)
        restored = StudentNote.objects.get(pk=note.pk)
        self.assertEqual((restored.text, restored.created_at, restored.creator_username), (note.text, note.created_at, 'tch'))
        self.assertIsNone(restored.created_by_id)
        self.assertIsNone(restored.edited_by_id)

    def test_sqlite_backup_keeps_matching_ownership(self):
        note = self.make_note()
        path = sqlite_transfer.temp_backup_path()
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        sqlite_transfer.export_to_file(path)
        sqlite_transfer.import_from_file(path)
        restored = StudentNote.objects.get(pk=note.pk)
        self.assertEqual(restored.created_by_id, self.u['teacher'].pk)
        self.assertEqual(restored.created_at, note.created_at)
        self.assertTrue(student_notes.can_edit(self.u['teacher'], restored))

    def test_old_sqlite_backup_warns_before_cascading_notes(self):
        import sqlite3
        note = self.make_note()
        path = sqlite_transfer.temp_backup_path()
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        sqlite_transfer.export_to_file(path)
        with sqlite3.connect(path) as db:
            db.execute('DROP TABLE halaqat_studentnote')
        with self.assertRaisesMessage(ValueError, 'halaqat_studentnote'):
            sqlite_transfer.import_from_file(path)
        self.assertTrue(StudentNote.objects.filter(pk=note.pk).exists())

    def test_excel_replace_cannot_delete_notes(self):
        from openpyxl import Workbook
        note = self.make_note()
        wb = Workbook()
        wb.active.title = 'الطلاب'
        wb.active.append(['اسم الطالب', 'رقم الهاتف'])
        with self.assertRaisesMessage(ValueError, 'ملاحظات طلاب'):
            import_workbook(wb, mode='replace')
        self.assertTrue(StudentNote.objects.filter(pk=note.pk).exists())

    def test_deleted_user_does_not_erase_editor_name(self):
        note = self.make_note()
        self.u['teacher'].delete()
        note.refresh_from_db()
        self.assertIsNone(note.created_by_id)
        self.assertEqual((note.creator_username, note.editor_username), ('tch', 'tch'))
