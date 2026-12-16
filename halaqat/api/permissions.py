"""
صلاحيات واجهة الأستاذ.

القاعدة الذهبية: **كل شيء محصور في حلقات الأستاذ**. لا يُعاد أي سجل — حتى لو طُلب
معرّفه صراحةً في المسار — إن كانت حلقته ليست من حلقات المستخدم.
المدير العام (superuser) وحده يرى كل الحلقات، وحساب «مشاهد» ممنوع من الواجهة تماماً.
"""
from django.utils import timezone
from rest_framework import permissions

from ..models import Circle, TeacherAccount
from ..roles import is_viewer, is_unlinked_teacher, teacher_of


class IsTeacherOrAdmin(permissions.BasePermission):
    """يمنع حساب «مشاهد» (للقراءة فقط على صفحات محددة) من الواجهة."""

    message = 'هذه الواجهة للأساتذة والإدارة فقط.'

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if is_viewer(user) or is_unlinked_teacher(user):
            return False
        return True


def allowed_circle_ids(user):
    """معرّفات الحلقات المسموح بها لهذا المستخدم (None للمدير = كل الحلقات)."""
    if is_unlinked_teacher(user):
        return set()
    teacher = teacher_of(user)
    if teacher is None:
        return None
    ids = set(Circle.objects.filter(teacher=teacher).values_list('id', flat=True))
    ids |= set(Circle.objects.filter(substitute_teacher=teacher,
                                     substitute_date=timezone.localdate()).values_list('id', flat=True))
    ids |= set(TeacherAccount.objects.filter(user=user)
               .values_list('teacher__circles__id', flat=True))
    return {i for i in ids if i}


def can_access_circle(user, circle_id):
    allowed = allowed_circle_ids(user)
    return allowed is None or circle_id in allowed
