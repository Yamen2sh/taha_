"""
محرّك الصلاحيات الموحَّد: الأدوار والقدرات (capabilities).

مصدر واحد تقرأ منه الواجهة البرمجية (`/api/app/v1/`) والموقع (الوسيط وصفحة السبر)، فلا يختلف
ما يستطيعه الحساب في التطبيق عمّا يستطيعه في الموقع.

الأدوار:
  developer     إداري ومطوّر   — المدير العام (superuser): كل شيء، حتى أدوات المطوّر وإدارة الحسابات.
  admin         إداري دون مطوّر — حساب عادي ليس مشاهداً ولا أستاذاً: يدير الطلاب والحلقات والأساتذة
                                   والمساعد الإحصائي… لكن لا يرى أدوات المطوّر ولا إدارة الحسابات.
  teacher       أستاذ           — حلقاته فقط: حضور وتسميع وإحصاءات؛ يطّلع على السبر فقط.
  teacher_sabr  أستاذ + سبر     — كالأستاذ، ويضيف السبر ويعدّله لطلاب حلقاته (دون حذف).
  viewer        مشاهد           — إحصاءات وسبر (يضيف ويعدّل) بلا أي شيء آخر.

القاعدة الثابتة: أي قدرة غير مذكورة صراحةً لدور ما فهي محظورة عليه.
"""

ROLE_DEVELOPER = 'developer'
ROLE_ADMIN = 'admin'
ROLE_TEACHER = 'teacher'
ROLE_TEACHER_SABR = 'teacher_sabr'
ROLE_VIEWER = 'viewer'

ROLE_LABELS = {
    ROLE_DEVELOPER: 'إداري ومطوّر',
    ROLE_ADMIN: 'إداري',
    ROLE_TEACHER: 'أستاذ',
    ROLE_TEACHER_SABR: 'أستاذ (يضيف السبر)',
    ROLE_VIEWER: 'مشاهد',
}

# القدرة ⇒ وصفها (تُنشر في الواجهة وفي التوثيق)
CAPABILITIES = {
    # ── العمل اليومي ──
    'circles.read': 'عرض الحلقات وطلابها وحضور اليوم',
    'attendance.write': 'تسجيل حضور الطلاب والأستاذ',
    'students.read': 'البحث عن الطلاب وعرض ملف الطالب',
    'student_notes.read': 'عرض ملاحظات الطلاب ضمن النطاق',
    'student_notes.write': 'إضافة ملاحظات الطلاب وتعديل وحذف المسموح منها',
    'students.contacts': 'رؤية أرقام هواتف الطلاب',
    'students.edit': 'تعديل بيانات الطالب (الأستاذ: طلاب حلقته، دون نقله)',
    'recitation.write': 'تسجيل التسميع وتعديله وحذفه',
    'sabr.read': 'الاطلاع على السبر',
    'sabr.add': 'إضافة سبر',
    'sabr.update': 'تعديل سبر',
    'sabr.delete': 'حذف سبر',
    'stats.read': 'الإحصائيات',
    'absentees.read': 'قائمة الغائبين',
    'courses.read': 'عرض الدورات وحضورها',
    'courses.attendance': 'تسجيل حضور الدورات (طلابها وأساتذتها)',
    'teachers.read': 'عرض الأساتذة',
    # ── الإدارة ──
    'students.manage': 'إضافة الطلاب وفصلهم وإعادتهم ونقلهم وقائمة الانتظار',
    'circles.manage': 'إضافة الحلقات وتعديلها وحذفها وترتيبها وربط الأساتذة بها',
    'teachers.manage': 'إضافة الأساتذة وتعديلهم وحذفهم',
    'courses.manage': 'إدارة الدورات',
    'assistant.use': 'المساعد الإحصائي',
    'phones.manage': 'صفحة أرقام الطلاب ومجموعات واتساب وفحص العضوية',
    'viewers.manage': 'إنشاء حسابات المشاهدين وحذفها',
    'teachers.attendance': 'تفقّد الأساتذة غير المرتبطين بحلقة (التفقد العام)',
    # ── المطوّر ──
    'accounts.manage': 'إدارة حسابات الأساتذة وصلاحياتهم (ومنها صلاحية السبر)',
    'developer.tools': 'أدوات المطوّر: الترحيلات والكاش والذكاء الاصطناعي ونقل البيانات',
    'backup.send': 'إرسال النسخة الاحتياطية',
}

_TEACHER_CAPS = frozenset({
    'circles.read', 'attendance.write', 'students.read', 'students.contacts', 'students.edit',
    'student_notes.read', 'student_notes.write',
    'recitation.write', 'sabr.read', 'stats.read', 'absentees.read', 'courses.read', 'courses.attendance',
    'teachers.read',
})
_ADMIN_CAPS = _TEACHER_CAPS | frozenset({
    'sabr.add', 'sabr.update', 'sabr.delete',
    'students.manage', 'circles.manage', 'teachers.manage', 'courses.manage', 'assistant.use', 'phones.manage',
    'viewers.manage', 'teachers.attendance',
})
_ROLE_CAPS = {
    ROLE_DEVELOPER: frozenset(CAPABILITIES),
    ROLE_ADMIN: _ADMIN_CAPS,
    ROLE_TEACHER: _TEACHER_CAPS,
    ROLE_TEACHER_SABR: _TEACHER_CAPS | {'sabr.add', 'sabr.update'},
    ROLE_VIEWER: frozenset({'stats.read', 'sabr.read', 'sabr.add', 'sabr.update', 'students.read'}),
}

# أدوار تعمل على نطاق حلقاتها فقط
SCOPED_ROLES = {ROLE_TEACHER, ROLE_TEACHER_SABR}


def role_of(user):
    """دور الحساب، أو None إن لم يكن له دور صالح (غير مسجَّل/معطَّل/أستاذ غير مربوط)."""
    if not user or not getattr(user, 'is_authenticated', False) or not user.is_active:
        return None
    if user.is_superuser:
        return ROLE_DEVELOPER
    from . import roles
    if roles.is_viewer(user):
        return ROLE_VIEWER
    from .models import TeacherAccount
    try:
        account = user.teacher_account
    except TeacherAccount.DoesNotExist:
        account = None
    if account is not None:
        return ROLE_TEACHER_SABR if account.can_add_sabr else ROLE_TEACHER
    if roles.is_unlinked_teacher(user):
        return None                      # حساب أستاذ فُكّ ربطه: لا وصول حتى يُربط من جديد
    return ROLE_ADMIN


def capabilities_of_role(role):
    return _ROLE_CAPS.get(role, frozenset())


def capabilities(user):
    return capabilities_of_role(role_of(user))


def has_cap(user, cap):
    return cap in capabilities(user)


def teacher_can_add_sabr(user):
    """هل هذا الحساب أستاذ مُنح صلاحية إضافة السبر؟ (للوسيط وصفحة السبر في الموقع)."""
    return role_of(user) == ROLE_TEACHER_SABR
