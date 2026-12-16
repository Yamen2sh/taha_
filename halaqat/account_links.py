"""
ربط حسابات الأساتذة يُحذف تلقائياً مع حذف الأستاذ، فيُقفل الحساب بعد أي استيراد «استبدال».
نلتقط الروابط قبل الاستيراد ونعيدها بعده.
"""
from django.contrib.auth.models import Group, User

from .models import Teacher, TeacherAccount
from .roles import TEACHER_GROUP


def snapshot():
    """[(اسم المستخدم، معرّف الأستاذ، اسم الأستاذ)]"""
    return list(TeacherAccount.objects.values_list('user__username', 'teacher_id', 'teacher__name'))


def restore(links):
    """يطابق الأستاذ بالمعرّف والاسم معاً، وإلا بالاسم إن لم يتكرر. يعيد عدد ما أُعيد."""
    group = None
    restored = 0
    for username, teacher_id, teacher_name in links:
        user = User.objects.filter(username=username, is_superuser=False).first()
        if user is None or TeacherAccount.objects.filter(user=user).exists():
            continue
        teacher = Teacher.objects.filter(pk=teacher_id, name=teacher_name).first()
        if teacher is None:
            same = list(Teacher.objects.filter(name=teacher_name)[:2])
            teacher = same[0] if len(same) == 1 else None
        if teacher is None or TeacherAccount.objects.filter(teacher=teacher).exists():
            continue
        group = group or Group.objects.get_or_create(name=TEACHER_GROUP)[0]
        user.groups.add(group)
        TeacherAccount.objects.create(user=user, teacher=teacher)
        restored += 1
    return restored
