"""
أنواع الحسابات:
  - الحساب الإداري (superuser/staff أو أي مستخدم ليس ضمن مجموعة المشاهدين): صلاحيات كاملة.
  - حساب «مشاهد»: يرى صفحة الإحصائيات وصفحة السبر فقط (قراءة فقط، بلا تسجيل/تعديل/حذف).
"""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import resolve, Resolver404
from django.utils import timezone

VIEWER_GROUP = 'مشاهد'

# أسماء المسارات المسموح بها لحساب المشاهد
VIEWER_ALLOWED_URLS = {
    'login', 'logout',
    'stats_page', 'export_stats_pdf',
    'sabr_page', 'sabr_student_info', 'sabr_add', 'sabr_update',   # المشاهد يضيف ويعدّل السبر (بدون حذف)
    'help_page',
    'students_index',                    # قائمة الأسماء للبحث المحلي
    'student_profile', 'student_quick_stats',   # الضغط على اسم الطالب من الإحصائيات/السبر
}


def is_viewer(user):
    if not user.is_authenticated or user.is_superuser:
        return False
    cache = getattr(user, '_is_viewer_cache', None)
    if cache is None:
        cache = user.groups.filter(name=VIEWER_GROUP).exists()
        user._is_viewer_cache = cache
    return cache


TEACHER_GROUP = 'أستاذ'

# حساب الأستاذ: قائمة سماح. أي صفحة جديدة تبقى مغلقة عليه حتى تُضاف هنا.
TEACHER_ALLOWED_URLS = {
    'login', 'logout', 'service_worker', 'help_page', 'home',
    'circles_list', 'circle_detail', 'save_attendance',
    'sabr_page', 'sabr_student_info',                      # اطلاع فقط
    'recitation_page', 'recitation_student_info',
    'recitation_add', 'recitation_update', 'recitation_delete',
    'student_profile', 'student_quick_stats', 'student_contacts', 'edit_student',
    'student_phones_json', 'student_daily_report',
    'student_note_add', 'student_note_update', 'student_note_delete',
    'search_students', 'students_index',
    'absentees_list', 'export_attendance_csv', 'stats_page', 'export_stats_pdf',
    'courses_list', 'course_detail', 'save_course_attendance', 'export_course_attendance_csv',
    'teacher_profile',                                     # ملفه فقط (يُفحص في الصفحة)
}
# مسارات تحرس نفسها بصلاحياتها (واجهة REST وتطبيق الأساتذة)
_TEACHER_API_PREFIXES = ('/api/v1/teacher/', '/api/teacher-app/', '/api/app/')

# صفحات إضافية تُفتح لأستاذ مُنح «يستطيع إضافة السبر» (الإضافة والتعديل دون الحذف — كالمشاهد)
TEACHER_SABR_URLS = {'sabr_add', 'sabr_update'}


def _teacher_extra_urls(user):
    from .permissions import teacher_can_add_sabr
    return TEACHER_SABR_URLS if teacher_can_add_sabr(user) else ()


def teacher_of(user):
    """الأستاذ المرتبط بهذا الحساب (أو None). المدير العام بلا ارتباط — يرى كل شيء."""
    if not user or not user.is_authenticated or user.is_superuser:
        return None
    from .models import TeacherAccount
    try:
        acc = user.teacher_account
    except TeacherAccount.DoesNotExist:
        return None
    return acc.teacher


def is_unlinked_teacher(user):
    """حساب معلّم فُك ربطه لا يتحول إلى حساب إداري تلقائياً."""
    return bool(user and user.is_authenticated and not user.is_superuser
                and user.groups.filter(name=TEACHER_GROUP).exists()
                and teacher_of(user) is None)


def scoped_circles(user, circles):
    """
    يضيّق قائمة الحلقات حسب صلاحية المستخدم:
      • المدير العام (أو أي حساب إداري غير مرتبط بأستاذ): كل الحلقات.
      • حساب أستاذ: حلقاته هو فقط (الأساسية + البديلة)، زائد أي حلقة رُبط بها صراحةً
        في «ربط حسابات الأساتذة».
    `circles` قائمة قواميس من cache_utils.circles().
    """
    teacher = teacher_of(user)
    if teacher is None:
        return list(circles)
    today = timezone.localdate().isoformat()
    allowed = set()
    temporary = set()
    for c in circles:
        if (c.get('teacher') or {}).get('id') == teacher.id:
            allowed.add(c['id'])
        sub = c.get('substitute') or {}
        if sub.get('id') == teacher.id and sub.get('date') == today:   # بديل ليوم الربط فقط
            temporary.add(c['id'])
    from .models import TeacherAccount
    try:
        extra = set(TeacherAccount.objects.filter(user=user).values_list('teacher__circles__id', flat=True))
        allowed |= {x for x in extra if x}
    except Exception:
        pass
    # حلقاته أولاً، ثم المؤقتة بالتوازي معها (موسومة temporary) — دون تغيير اسم أستاذها
    own = [c for c in circles if c['id'] in allowed]
    return own + [dict(c, temporary=True) for c in circles
                  if c['id'] in temporary and c['id'] not in allowed]


def can_use_circle(user, circle_id):
    """هل يملك المستخدم حق الوصول إلى هذه الحلقة؟ (المدير: نعم دائماً)."""
    teacher = teacher_of(user)
    if teacher is None:
        return True
    if not circle_id:
        return False
    from .models import Circle, TeacherAccount
    if Circle.objects.filter(pk=circle_id, teacher=teacher).exists():
        return True
    if Circle.objects.filter(pk=circle_id, substitute_teacher=teacher,
                             substitute_date=timezone.localdate()).exists():
        return True
    return TeacherAccount.objects.filter(user=user, teacher__circles__id=circle_id).exists()


def can_use_student(user, student):
    """حساب الأستاذ لا يصل إلا إلى طلاب حلقاته."""
    return teacher_of(user) is None or can_use_circle(user, student.circle_id)


def admin_account_required(view_func):
    """الأدوات الإدارية العامة لا تُتاح للحساب المرتبط بأستاذ أو للمشاهد."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if teacher_of(request.user) is not None or is_unlinked_teacher(request.user) or is_viewer(request.user):
            if request.method != 'GET' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': False, 'error': 'هذه الصفحة للإدارة فقط'}, status=403)
            return HttpResponseForbidden('هذه الصفحة للإدارة فقط')
        return view_func(request, *args, **kwargs)
    return _wrapped


def superuser_required(view_func):
    """
    يقصر الصفحة على المدير العام (superuser): صفحة المطور، النسخ الاحتياطي، الاستيراد والترحيل.
    غير المسجَّل ⇒ صفحة الدخول. مسجَّل لكنه ليس مديراً عاماً ⇒ رفض:
    JSON 403 للطلبات غير GET أو AJAX، وإلا عودة للرئيسية برسالة.
    """
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if request.user.is_superuser:
            return view_func(request, *args, **kwargs)
        text = 'هذه الصفحة للمدير العام فقط'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.method != 'GET':
            return JsonResponse({'ok': False, 'msg': text, 'error': text}, status=403)
        messages.error(request, text + '.')
        return redirect('home')
    return login_required(_wrapped)


class ViewerAccessMiddleware:
    """يحصر حساب المشاهد في الصفحات المسموح بها فقط."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and is_unlinked_teacher(user):
            try:
                name = resolve(request.path_info).url_name
            except Resolver404:
                name = None
            if name not in {'login', 'logout', 'teacher_app_ping'}:
                text = 'حساب الأستاذ غير مرتبط حالياً؛ راجع الإدارة.'
                if request.path_info.startswith('/api/') or request.method != 'GET':
                    return JsonResponse({'ok': False, 'error': text}, status=403)
                return HttpResponseForbidden(text)
        if (user is not None and teacher_of(user) is not None
                and not request.path_info.startswith(_TEACHER_API_PREFIXES)):
            try:
                view_name = resolve(request.path_info).view_name     # يشمل النطاق: admin:login ≠ login
            except Resolver404:
                view_name = None
            if (view_name is not None and view_name not in TEACHER_ALLOWED_URLS
                    and view_name not in _teacher_extra_urls(user)):
                text = 'هذه الصفحة غير متاحة لحساب الأستاذ'
                if request.method != 'GET' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return JsonResponse({'ok': False, 'error': text}, status=403)
                return HttpResponseForbidden(text)
        if user is not None and is_viewer(user):
            # واجهة REST تحرس نفسها بصلاحياتها (IsTeacherOrAdmin) وتردّ 403 JSON،
            # فلا نحولها إلى إعادة توجيه لصفحة الإحصاءات.
            if request.path_info.startswith('/api/'):
                return self.get_response(request)
            try:
                name = resolve(request.path_info).url_name
            except Resolver404:
                name = None
            if name not in VIEWER_ALLOWED_URLS:
                is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                if is_ajax or request.method != 'GET':
                    return JsonResponse({'ok': False, 'error': 'هذا الحساب للعرض فقط'}, status=403)
                return redirect('stats_page')
        return self.get_response(request)


# عناصر التنقّل: (اسم المسار، المفتاح active_nav، الأيقونة، النص)
# الشريط الأساسي (يظهر في الجوال أسفل الشاشة): الأعمال اليومية فقط، بأسماء قصيرة لا تتشابه.
_NAV_MAIN = [
    ('home', 'home', '🏠', 'الرئيسية'),
    ('recitation_page', 'recitation', '📅', 'اليومية'),
    ('absentees_list', 'absentees', '🚫', 'الغائبون'),
    ('sabr_page', 'sabr', '📝', 'السبر'),
    ('stats_page', 'stats', '📊', 'الإحصائيات'),
]
# قائمة «المزيد»: كل ما عدا ذلك مجمَّعاً بحسب الغرض (اسم المجموعة، [عناصرها]).
_NAV_GROUPS = [
    ('الطلاب والأساتذة', [
        ('teachers_list', 'teachers', '👨‍🏫', 'الأساتذة'),
        ('phones_page', 'phones', '📇', 'أرقام الطلاب'),
        ('withdrawn_students', 'withdrawn', '⏳', 'المفصولون والانتظار'),
    ]),
    ('الأنشطة', [
        ('courses_list', 'courses', '🎓', 'الدورات'),
    ]),
    ('الإدارة', [
        ('admin_panel', 'admin', '⚙️', 'لوحة التحكم'),
    ]),
    ('المطوّر', [                                           # كل أدوات المطوّر معاً (للمدير العام فقط)
        ('developer_page', 'developer', '🛠', 'أدوات المطوّر'),
        ('swagger_ui', 'api_docs', '🔌', 'توثيق API'),
    ]),
    ('مساعدة', [
        ('help_page', 'help', '❓', 'كيفية الاستخدام'),
    ]),
]
_DEVELOPER_URLS = {'developer_page', 'swagger_ui'}
_NAV_MORE = [item for _title, items in _NAV_GROUPS for item in items]     # للتوافق (تظليل زر «المزيد»)
_NAV_VIEWER_MAIN = [
    ('stats_page', 'stats', '📊', 'الإحصائيات'),
    ('sabr_page', 'sabr', '📝', 'السبر'),
]
_NAV_VIEWER_MORE = [
    ('help_page', 'help', '❓', 'كيفية الاستخدام'),
]


def teacher_labels(circle_count):
    """تسميات التبويبات لحساب الأستاذ (بمفاتيح active_nav)، بالمفرد إن كانت له حلقة واحدة."""
    one = circle_count <= 1
    return {
        'absentees': 'غائبو حلقتي' if one else 'غائبو حلقاتي',
        'sabr': 'سبر طلابي',
        'stats': 'إحصائياتي',
        'courses': 'دوراتي',
        'teachers': 'ملفي',
        'circles': 'حلقتي' if one else 'حلقاتي',
    }


def _nav(items):
    from django.urls import reverse
    return [{'url': reverse(n), 'key': k, 'icon': i, 'label': l} for n, k, i, l in items]


def schema_context(request):
    """
    تنبيه عام لأي مستخدم إداري: إن كانت هناك ترحيلات غير مطبَّقة (أو جدول مفقود)
    يظهر شريط تحذير في أعلى كل صفحة مع رابط مباشر لصفحة المطور.
    النتيجة مُخزَّنة في الكاش 60 ثانية حتى لا يُسأل محرّك الترحيلات في كل طلب.
    """
    user = getattr(request, 'user', None)
    if not (user and user.is_authenticated):
        return {}
    from django.core.cache import caches
    cache = caches['memory']      # ذاكرة العملية: بلا استعلام قاعدة بيانات في كل صفحة (الافتراضي DatabaseCache)
    data = cache.get('schema_alert')
    if data is None:
        try:
            from . import schema_guard
            status = schema_guard.schema_status()
            data = {'count': status['pending_count'], 'missing': status['missing_tables']}
        except Exception:                      # noqa: BLE001 — لا نُعطّل أي صفحة بسبب التنبيه
            data = {'count': 0, 'missing': []}
        cache.set('schema_alert', data, 60)
    return {'schema_alert': data}


def roles_context(request):
    user = getattr(request, 'user', None)
    viewer = bool(user and is_viewer(user))
    if not (user and user.is_authenticated):
        return {'is_viewer': False}
    is_super = bool(user.is_superuser)
    teacher = teacher_of(user)
    is_teacher_account = teacher is not None
    # صفحة المطور للمدير العام فقط: لا يظهر رابطها لغيره
    if viewer:
        groups = [('مساعدة', list(_NAV_VIEWER_MORE))]
    else:
        groups = []
        for title, items in _NAV_GROUPS:
            kept = [i for i in items
                    if (is_super or i[0] not in _DEVELOPER_URLS)
                    and (not is_teacher_account or i[0] in TEACHER_ALLOWED_URLS)]
            if kept:
                groups.append((title, kept))
    nav_groups = [{'title': title, 'items': _nav(items)} for title, items in groups]
    if is_teacher_account:
        from django.urls import reverse
        mine = {'url': reverse('teacher_profile', args=[teacher.id]), 'key': 'teachers', 'icon': '👤', 'label': 'ملفي'}
        nav_groups.insert(0, {'title': 'حسابي', 'items': [mine]})
    main = _nav(_NAV_VIEWER_MAIN if viewer else _NAV_MAIN)
    labels = {}
    if is_teacher_account:
        from . import cache_utils
        labels = teacher_labels(len(scoped_circles(user, cache_utils.circles())))
        for item in main + [it for g in nav_groups for it in g['items']]:
            item['label'] = labels.get(item['key'], item['label'])
    nav_more = [it for g in nav_groups for it in g['items']]
    return {
        'my': labels,
        'own_teacher_id': teacher.id if teacher else None,
        'is_viewer': viewer,
        'is_superuser': is_super,
        'is_teacher_account': is_teacher_account,
        'nav_main': main,
        'nav_more': nav_more,
        'nav_groups': nav_groups,
    }
