"""ملاحظات الطلاب: نطاق القراءة وصلاحية التعديل المشتركان بين الموقع والتطبيق."""
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from . import permissions, roles
from .models import Student, StudentNote

MAX_NOTE_LENGTH = 4000


def accessible_students(user):
    if not permissions.has_cap(user, 'student_notes.read'):
        return Student.objects.none()
    teacher = roles.teacher_of(user)
    if teacher is None:
        return Student.objects.all()
    return Student.objects.filter(Q(circle__teacher=teacher) | Q(
        circle__substitute_teacher=teacher, circle__substitute_date=timezone.localdate()))


def visible_notes(user):
    return StudentNote.objects.filter(student__in=accessible_students(user)).select_related('student', 'student__circle')


def can_edit(user, note):
    if not permissions.has_cap(user, 'student_notes.write'):
        return False
    teacher = roles.teacher_of(user)
    if teacher is None:
        return True
    circle = note.student.circle
    in_scope = circle is not None and (circle.teacher_id == teacher.pk or (
        circle.substitute_teacher_id == teacher.pk and circle.substitute_date == timezone.localdate()))
    return in_scope and note.created_by_id == user.pk


def clean_text(text):
    if not isinstance(text, str) or not text.strip():
        raise ValidationError('أدخل نص الملاحظة.')
    text = text.strip()
    if len(text) > MAX_NOTE_LENGTH:
        raise ValidationError('يجب ألا تزيد الملاحظة على 4000 حرف.')
    return text


def create_note(user, student, text):
    name = user.get_username()
    return StudentNote.objects.create(student=student, text=clean_text(text), created_by=user,
                                      edited_by=user, creator_username=name, editor_username=name)


def update_note(user, note, text):
    note.text = clean_text(text)
    note.edited_by = user
    note.editor_username = user.get_username()
    note.save(update_fields=['text', 'edited_by', 'editor_username', 'updated_at'])
    return note


def serialize(user, note):
    return {'id': note.pk, 'student': {'id': note.student_id, 'name': note.student.name},
            'text': note.text, 'created_at': note.created_at.isoformat(),
            'updated_at': note.updated_at.isoformat(),
            'created_by': note.creator_username, 'edited_by': note.editor_username,
            'can_edit': can_edit(user, note)}
