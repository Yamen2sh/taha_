"""
واجهة التطبيق الموحَّدة لكل الأدوار — `/api/app/v1/`.

يستهلكها تطبيق Flutter الجديد (بديل واجهات الموقع). تخدم الأدوار الأربعة:
  • إداري ومطوّر   (developer)     • إداري دون مطوّر (admin)
  • أستاذ           (teacher)       • أستاذ يضيف السبر (teacher_sabr)
  (+ المشاهد viewer: إحصاءات وسبر فقط، كما في الموقع.)

المبادئ:
  1. **صلاحية واحدة للموقع والتطبيق**: كل نقطة تحدّد «القدرة» المطلوبة (`halaqat.permissions`)،
     والنطاق (الأستاذ يرى حلقاته فقط) يُفرض بنفس دوال الموقع (`roles.can_use_circle/student`).
  2. **لا منطق مكرّر**: الحضور والتسميع والإحصاءات تُستدعى من نفس دوال واجهة الأساتذة والموقع؛ وعمليات الإدارة
     التي تُرجع JSON أصلاً في الموقع تُستدعى كما هي عبر «محوّل طلب» فتتطابق قواعدها حرفياً.
  3. التوكن Bearer موقَّع (نفس آلية تطبيق الأساتذة): بلا جلسات ولا CSRF، ويسقط بتغيير كلمة المرور.
  4. كل مسار مسجَّل في جدول `ROUTES` الذي يُولَّد منه الموجّه (urls) وتوثيق OpenAPI معاً.

شكل الردّ دائماً: `{"ok": true, ...}` أو `{"ok": false, "error": "..."}` برمز HTTP مناسب.
"""
import datetime
import inspect
import json
import re
from functools import wraps

from django.contrib.auth import authenticate as django_authenticate
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import path
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import cache_utils, daily_report, permissions as P, roles, student_notes, throttle, views
from . import teacher_api as T
from .forms import CircleForm, CourseForm, StudentForm, TeacherForm
from django.contrib.auth.models import User
from .models import (Attendance, Circle, Course, Recitation, Sabr, Student, Teacher,
                     TeacherAccount, PHONE_RELATIONS, age_from_birth_date)

API_VERSION = 'v1'
ROUTES = []                                  # كل مسار: dict(path, method, cap, fn, summary, ...)

# منطق واجهة الأساتذة بلا مصادقتها (تقبل `auth` بديل يحمل الحلقة المختارة وحدود النطاق)
_IMPL = {name: inspect.unwrap(getattr(T, name)) for name in (
    'circle_students', 'circle_attendance', 'circle_stats',
    'recitation_add', 'recitation_update', 'recitation_delete', 'student_recitations')}

_ok, _err, _body, _int, _date = T._ok, T._err, T._body, T._int, T._date


# ══════════════════════════════════════════════════════════════
#  المصادقة والنطاق
# ══════════════════════════════════════════════════════════════

class AppAuth(T._AppAuth):
    """المستخدم + دوره + قدراته + حلقاته (لأدوار النطاق المحدود)."""

    def __init__(self, user, role, circles=None):
        teacher = roles.teacher_of(user)
        super().__init__(user, teacher, circles or [])
        self.role = role
        self.caps = P.capabilities_of_role(role)
        self.scoped = role in P.SCOPED_ROLES

    def can_use(self, circle_id):
        if not circle_id:
            return False
        return any(c.id == circle_id for c in self.circles) if self.scoped else True

    def has(self, cap):
        return cap in self.caps

    def for_circle(self, circle):
        clone = AppAuth(self.user, self.role, [circle])
        return clone


def _scoped_circles(user, role):
    """حلقات الأستاذ: الأساسية ثم البديلة (لليوم) ثم المرتبطة صراحةً — بنفس منطق الموقع."""
    order = [c['id'] for c in roles.scoped_circles(user, cache_utils.circles())]    # حلقاته أولاً ثم المؤقتة
    by_id = Circle.objects.select_related('teacher').in_bulk(order)
    return [by_id[i] for i in order if i in by_id]


def authenticate(request):
    """يعيد AppAuth أو JsonResponse خطأ (401/403)."""
    uid = T.read_token(T._bearer(request))
    if not uid:
        return _err('انتهت الجلسة، أعد الدخول.', status=401)
    from django.contrib.auth import get_user_model
    user = get_user_model().objects.filter(pk=uid, is_active=True).first()
    if user is None:
        return _err('انتهت الجلسة، أعد الدخول.', status=401)
    role = P.role_of(user)
    if role is None:
        return _err('هذا الحساب غير مفعّل لأي دور — راجع الإدارة.', status=403)
    circles = _scoped_circles(user, role) if role in P.SCOPED_ROLES else []
    return AppAuth(user, role, circles)


def route(method, pattern, cap=None, summary='', *, params=None, body=None, tag='عام', doc='',
          content='application/json'):
    """
    يسجّل نقطة: المسار + الطريقة + القدرة المطلوبة (None = أي حساب صالح).
    المُزيِّن يتولّى CORS وعدم التخزين المؤقت (preflight) والمصادقة وفحص القدرة وطريقة HTTP.
    """
    def decorator(fn):
        @csrf_exempt
        @T.app_endpoint
        @wraps(fn)
        def view(request, *args, **kwargs):
            if request.method != method:
                return _err('الطريقة غير مسموحة.', status=405)
            auth = authenticate(request)
            if isinstance(auth, JsonResponse):
                return auth
            if cap and not auth.has(cap):
                return _err('هذه العملية غير متاحة لدورك (%s).' % P.ROLE_LABELS[auth.role], status=403)
            return fn(request, auth, *args, **kwargs)
        ROUTES.append({'path': pattern, 'method': method, 'cap': cap, 'view': view, 'summary': summary,
                       'params': params or [], 'body': body, 'tag': tag, 'doc': doc or (fn.__doc__ or '').strip(),
                       'name': fn.__name__, 'public': False, 'content': content})
        return view
    return decorator


def public_route(method, pattern, summary='', *, body=None, tag='الدخول', doc=''):
    """نقطة بلا توكن (دخول/اتصال)."""
    def decorator(fn):
        @csrf_exempt
        @T.app_endpoint
        @wraps(fn)
        def view(request, *args, **kwargs):
            if request.method != method:
                return _err('الطريقة غير مسموحة.', status=405)
            return fn(request, *args, **kwargs)
        ROUTES.append({'path': pattern, 'method': method, 'cap': None, 'view': view, 'summary': summary,
                       'params': [], 'body': body, 'tag': tag, 'doc': doc or (fn.__doc__ or '').strip(),
                       'name': fn.__name__, 'public': True, 'content': 'application/json'})
        return view
    return decorator


# ══════════════════════════════════════════════════════════════
#  أدوات مشتركة
# ══════════════════════════════════════════════════════════════

class _NoMessages:
    """بديل لإطار الرسائل: دوال الموقع تكتب رسائل لا معنى لها في JSON."""
    def add(self, *a, **k): return None
    def __iter__(self): return iter(())
    def __len__(self): return 0


def shim_request(auth, method='GET', data=None, query=None):
    """طلب Django مُصطنع باسم المستخدم لاستدعاء دوال الموقع كما هي (JSON فيها كما في الموقع)."""
    from django.http import QueryDict
    req = HttpRequest()
    req.method = method
    req.user = auth.user
    req.META['REMOTE_ADDR'] = '0.0.0.0'
    req.GET = QueryDict('', mutable=True)
    for k, v in (query or {}).items():
        req.GET[k] = '' if v is None else str(v)
    req.POST = QueryDict('', mutable=True)
    for k, v in (data or {}).items():
        req.POST[k] = '' if v is None else (','.join(map(str, v)) if isinstance(v, (list, tuple)) else str(v))
    req._messages = _NoMessages()
    return req


def call_view(view, auth, data=None, query=None, method='POST', args=()):
    """يستدعي دالة موقع تُرجع JSON ويمرّر ردّها كما هو (مع الحفاظ على رمز الخطأ)."""
    from django.core.exceptions import PermissionDenied
    from django.http import Http404
    try:
        response = view(shim_request(auth, method, data, query), *args)
    except Http404:
        return _err('العنصر غير موجود أو ليس ضمن نطاقك.', status=404)
    except PermissionDenied:
        return _err('غير مسموح.', status=403)
    if isinstance(response, JsonResponse):
        return response
    if response.status_code in (301, 302, 303, 307, 308):     # إعادة توجيه = نجاح بلا JSON
        return _ok()
    return response                                            # ملف (CSV/PDF) أو استجابة نصية كما هي


def _safe(value):
    """يحوّل سياق الموقع (قد يحوي كائنات/مجموعات) إلى JSON آمن."""
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_safe(v) for v in value]
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, 'pk') and hasattr(value, 'name'):
        return {'id': value.pk, 'name': value.name}
    return str(value)


def _get_student(auth, student_id, cap_scope=True):
    """الطالب أو (None، ردّ خطأ). الأستاذ يصل لطلاب حلقاته فقط."""
    student = Student.objects.select_related('circle', 'circle__teacher').filter(pk=student_id).first()
    if student is None:
        return None, _err('الطالب غير موجود.', status=404)
    if cap_scope and not roles.can_use_student(auth.user, student):
        return None, _err('هذا الطالب ليس في حلقاتك.', status=403)
    return student, None


def _circle_for(auth, circle_id):
    circle = Circle.objects.select_related('teacher', 'substitute_teacher').filter(pk=circle_id).first()
    if circle is None:
        return None, _err('الحلقة غير موجودة.', status=404)
    if not auth.can_use(circle.id):
        return None, _err('هذه الحلقة ليست من حلقاتك.', status=403)
    return circle, None


def _user_payload(auth):
    user = auth.user
    return {
        'id': user.id, 'username': user.get_username(),
        'name': (user.get_full_name() or user.get_username()),
        'role': auth.role, 'role_label': P.ROLE_LABELS[auth.role],
        'capabilities': sorted(auth.caps),
        'teacher': ({'id': auth.teacher.id, 'name': auth.teacher.name} if auth.teacher else None),
        'scoped': auth.scoped,
    }


def _teacher_json(t):
    return {'id': t.id, 'name': t.name} if t else None


def _student_row(s, with_phones=False):
    row = {'id': s.id, 'name': s.name, 'circle': ({'id': s.circle_id, 'name': s.circle.name} if s.circle_id else None),
           'age': age_from_birth_date(s.birth_date, timezone.localdate()) if s.birth_date else None,
           'notes': s.notes}
    if with_phones:
        row['phones'] = s.phone_entries()
    return row


# ══════════════════════════════════════════════════════════════
#  الدخول والهوية
# ══════════════════════════════════════════════════════════════

@public_route('POST', 'auth/login/', 'دخول بحساب الموقع ⇒ توكن + الدور والقدرات',
              body={'type': 'object', 'required': ['username', 'password'], 'properties': {
                  'username': {'type': 'string'}, 'password': {'type': 'string'}}})
def login(request):
    """يقبل كل الأدوار الصالحة. الأستاذ غير المربوط والحساب المعطَّل يُرفضان."""
    data = _body(request)
    username = str(data.get('username') or '').strip()
    password = str(data.get('password') or '')
    if not username or not password:
        return _err('أدخل اسم المستخدم وكلمة المرور.')
    if throttle.blocked(request, username):
        return _err(throttle.MESSAGE, status=429)
    user = django_authenticate(request, username=username, password=password)
    if user is None or not user.is_active:
        throttle.failed(request, username)
        return _err('اسم المستخدم أو كلمة المرور غير صحيحة.', status=401)
    throttle.succeeded(request, username)
    role = P.role_of(user)
    if role is None:
        return _err('هذا الحساب غير مفعّل لأي دور — راجع الإدارة.', status=403)
    auth = AppAuth(user, role, _scoped_circles(user, role) if role in P.SCOPED_ROLES else [])
    return _ok(token=T.make_token(user.id), user=_user_payload(auth))


@public_route('GET', 'ping/', 'اختبار اتصال عام')
def ping(request):
    return _ok(server='taha', api='app', version=API_VERSION, today=timezone.localdate().isoformat())


@route('GET', 'me/', None, 'بيانات الحساب: الدور والقدرات والحلقات المتاحة', tag='الدخول')
def me(request, auth):
    """يعتمد عليه التطبيق ليعرف ما يُظهره: الواجهة تُبنى من `capabilities` لا من اسم الدور."""
    return _ok(user=_user_payload(auth),
               circles=[{'id': c.id, 'name': c.name} for c in auth.circles] if auth.scoped else None,
               features=_features(auth), tabs=_tabs(auth))


def _features(auth):
    """تبويبات التطبيق المقترحة لهذا الدور (مشتقة من القدرات)."""
    caps = auth.caps
    feats = []
    for key, cap in (('home', 'circles.read'), ('recitation', 'recitation.write'), ('absentees', 'absentees.read'),
                     ('sabr', 'sabr.read'), ('stats', 'stats.read'), ('students', 'students.read'),
                     ('courses', 'courses.read'), ('teachers', 'teachers.read'),
                     ('manage', 'students.manage'), ('assistant', 'assistant.use'),
                     ('accounts', 'accounts.manage'), ('developer', 'developer.tools')):
        if cap in caps:
            feats.append(key)
    return feats


def _tabs(auth):
    """التبويبات بأسمائها المعروضة: نفس تسميات الموقع، وللأستاذ بصيغة «ملفي / حلقتي»."""
    feats = _features(auth)
    labels = {'home': 'الرئيسية', 'recitation': 'اليومية', 'absentees': 'الغائبون', 'sabr': 'السبر',
              'stats': 'الإحصائيات', 'courses': 'الدورات', 'teachers': 'الأساتذة'}
    if auth.teacher:
        labels.update(roles.teacher_labels(len(auth.circles)))
    keys = ['home', 'recitation', 'absentees', 'sabr', 'stats', 'courses', 'teachers']
    return [{'key': k, 'label': labels[k]} for k in keys if k in feats]


# ══════════════════════════════════════════════════════════════
#  الحلقات والحضور (يُعاد استعمال منطق واجهة الأساتذة)
# ══════════════════════════════════════════════════════════════

@route('GET', 'circles/', 'circles.read', 'الحلقات المتاحة للحساب', tag='الحلقات والحضور')
def circles_list(request, auth):
    qs = Circle.objects.select_related('teacher', 'substitute_teacher').annotate(
        n=Count('students', filter=Q(students__withdrawn_at__isnull=True, students__parked_at__isnull=True,
                                     students__waiting_since__isnull=True))
    ).order_by('display_order', 'name', 'id')
    if auth.scoped:
        qs = qs.filter(pk__in=[c.id for c in auth.circles])
    return _ok(circles=[{
        'id': c.id, 'name': c.name, 'description': c.description, 'display_order': c.display_order,
        'teacher': _teacher_json(c.teacher), 'substitute_teacher': _teacher_json(c.substitute_teacher),
        'student_count': c.n} for c in qs])


@route('GET', 'circles/<int:circle_id>/day/', 'circles.read', 'طلاب الحلقة وحالة حضور يوم',
       params=[{'name': 'date', 'in': 'query', 'description': 'YYYY-MM-DD (الافتراضي اليوم)'}],
       tag='الحلقات والحضور')
def circle_day(request, auth, circle_id):
    circle, error = _circle_for(auth, circle_id)
    return error or _IMPL['circle_students'](request, auth.for_circle(circle))


@route('POST', 'circles/<int:circle_id>/attendance/', 'attendance.write', 'حفظ حضور طلاب الحلقة أو أستاذها',
       body={'type': 'object', 'properties': {
           'date': {'type': 'string', 'format': 'date'},
           'records': {'type': 'array', 'items': {'type': 'object', 'properties': {
               'student_id': {'type': 'integer'},
               'status': {'type': 'string', 'enum': ['present', 'late', 'excused', 'absent']}}}},
           'kind': {'type': 'string', 'enum': ['teacher']}, 'status': {'type': 'string'}}},
       tag='الحلقات والحضور')
def circle_attendance(request, auth, circle_id):
    circle, error = _circle_for(auth, circle_id)
    return error or _IMPL['circle_attendance'](request, auth.for_circle(circle))


@route('GET', 'circles/<int:circle_id>/stats/', 'stats.read', 'إحصاءات حلقة في فترة',
       params=[{'name': 'from', 'in': 'query', 'required': True, 'description': 'YYYY-MM-DD'},
               {'name': 'to', 'in': 'query', 'required': True, 'description': 'YYYY-MM-DD'}],
       tag='الحلقات والحضور')
def circle_stats(request, auth, circle_id):
    circle, error = _circle_for(auth, circle_id)
    return error or _IMPL['circle_stats'](request, auth.for_circle(circle))


@route('GET', 'absentees/', 'absentees.read', 'الغائبون والمتأخرون والمستأذنون في يوم',
       params=[{'name': 'date', 'in': 'query', 'description': 'YYYY-MM-DD'},
               {'name': 'circle_id', 'in': 'query', 'description': 'تضييق على حلقة'}],
       tag='الحلقات والحضور')
def absentees(request, auth):
    raw = request.GET.get('date')
    day = _date(raw) if raw else timezone.localdate()
    if day is None:
        return _err('صيغة التاريخ غير صحيحة (YYYY-MM-DD).')
    circle_id = _int(request.GET.get('circle_id'))
    if circle_id and not auth.can_use(circle_id):
        return _err('هذه الحلقة ليست من حلقاتك.', status=403)
    data = views._absentees_data(auth.user, day, circle_id)

    def group(groups):
        return [{'circle': {'id': g['circle'].id, 'name': g['circle'].name},
                 'students': [{'id': r['student'].id, 'name': r['student'].name,
                               'week_absences': r['week_absences'], 'month_absences': r['month_absences'],
                               'history': r['history']} for r in g['rows']]} for g in groups]

    return _ok(date=day.isoformat(),
               absent=group(data['grouped_absentees']), excused=group(data['grouped_excused']),
               late=group(data['grouped_late']),
               totals={'absent': data['total_absent'], 'excused': data['total_excused'], 'late': data['total_late']})


@route('POST', 'absentees/update/', 'attendance.write', 'تعديل حالة طالب من قائمة الغائبين',
       body={'type': 'object', 'required': ['student_id', 'date', 'status'], 'properties': {
           'student_id': {'type': 'integer'}, 'date': {'type': 'string', 'format': 'date'},
           'status': {'type': 'string', 'enum': ['present', 'late', 'excused', 'absent']}}},
       tag='الحلقات والحضور')
def absentee_update(request, auth):
    """لا يحتاج التطبيق معرفة حلقة الطالب: تُستنتج منه وتُفحص صلاحيتها."""
    data = _body(request)
    student, error = _get_student(auth, _int(data.get('student_id'), 0))
    if error:
        return error
    day = _date(data.get('date'))
    status = str(data.get('status') or '')
    if day is None or day > timezone.localdate():
        return _err('تاريخ غير صالح (YYYY-MM-DD وغير مستقبلي).')
    if status not in dict(Attendance.STATUS_CHOICES):
        return _err('الحالة غير صالحة.')
    if not student.circle_id or student.withdrawn_at or student.parked_at or student.waiting_since:
        return _err('الطالب ليس في حلقة حالياً.')
    Attendance.objects.update_or_create(student=student, date=day, defaults={'status': status})
    cache_utils.invalidate_stats()
    return _ok(student_id=student.id, date=day.isoformat(), status=status)


def _report_request(request, auth, student_id):
    student, error = _get_student(auth, student_id)
    if error:
        return None, error
    day = daily_report.parse_day(request.GET.get('date'))
    if day is None:
        return None, _err('صيغة التاريخ غير صحيحة (YYYY-MM-DD).')
    return daily_report.data(student, day), None


_DATE_PARAM = [{'name': 'date', 'in': 'query', 'description': 'YYYY-MM-DD (الافتراضي اليوم)'}]


@route('GET', 'students/<int:student_id>/daily-report/', 'students.read',
       'تقرير الإنجاز اليومي: الحضور والتسميع والسبر', params=_DATE_PARAM, tag='الطلاب')
def daily_report_json(request, auth, student_id):
    report, error = _report_request(request, auth, student_id)
    if error:
        return error
    if not auth.has('sabr.read'):
        report['sabr'] = []
    return _ok(**report)


@route('GET', 'students/<int:student_id>/daily-report.png', 'students.read',
       'صورة تقرير الإنجاز اليومي (PNG)', params=_DATE_PARAM, tag='الطلاب')
def daily_report_png(request, auth, student_id):
    report, error = _report_request(request, auth, student_id)
    if error:
        return error
    if not auth.has('sabr.read'):
        report['sabr'] = []
    return HttpResponse(daily_report.render_png(report), content_type='image/png')


@route('GET', 'phone-relations/', None, 'خيارات صلة القرابة لأرقام الطلاب', tag='الطلاب')
def phone_relations(request, auth):
    return _ok(relations=list(PHONE_RELATIONS))


# ══════════════════════════════════════════════════════════════
#  الطلاب
# ══════════════════════════════════════════════════════════════

_STATUSES = ('active', 'waiting', 'withdrawn', 'parked')


@route('GET', 'students/', 'students.read', 'بحث وقائمة الطلاب',
       params=[{'name': 'q', 'in': 'query', 'description': 'جزء من الاسم (يتجاهل الهمزات والتشكيل)'},
               {'name': 'circle_id', 'in': 'query'},
               {'name': 'status', 'in': 'query', 'description': 'active (الافتراضي) | waiting | withdrawn | parked — غير النشطين لمن يملك students.manage'},
               {'name': 'limit', 'in': 'query'}, {'name': 'offset', 'in': 'query'}],
       tag='الطلاب')
def students_list(request, auth):
    from .ai_query import norm_ar
    status = request.GET.get('status') or 'active'
    if status not in _STATUSES:
        return _err('الحالة غير صالحة.')
    if status != 'active' and not auth.has('students.manage'):
        return _err('عرض غير النشطين للإدارة فقط.', status=403)
    limit = max(1, min(_int(request.GET.get('limit'), 50), 200))
    offset = max(0, _int(request.GET.get('offset'), 0))
    circle_id = _int(request.GET.get('circle_id'))
    if circle_id and not auth.can_use(circle_id):
        return _err('هذه الحلقة ليست من حلقاتك.', status=403)

    qs = Student.objects.select_related('circle')
    if status == 'active':
        qs = qs.filter(circle__isnull=False, withdrawn_at__isnull=True, parked_at__isnull=True,
                       waiting_since__isnull=True)
    elif status == 'waiting':
        qs = qs.filter(waiting_since__isnull=False, withdrawn_at__isnull=True)
    elif status == 'withdrawn':
        qs = qs.filter(withdrawn_at__isnull=False)
    else:
        qs = qs.filter(parked_at__isnull=False, withdrawn_at__isnull=True)
    if auth.scoped:
        qs = qs.filter(circle_id__in=[c.id for c in auth.circles])
    if circle_id:
        qs = qs.filter(circle_id=circle_id)
    words = norm_ar(request.GET.get('q') or '').split()
    rows = list(qs.order_by('name', 'id'))
    if words:
        rows = [s for s in rows if all(w in norm_ar(s.name) for w in words)]
    total = len(rows)
    page = rows[offset:offset + limit]
    with_phones = auth.has('students.contacts')
    if with_phones:
        ids = [s.id for s in page]
        by_id = {s.id: s for s in Student.objects.filter(id__in=ids).prefetch_related('extra_phones')}
        page = [by_id[s.id] for s in page]
    return _ok(total=total, limit=limit, offset=offset, students=[_student_row(s, with_phones) for s in page])


@route('GET', 'students/<int:student_id>/', 'students.read', 'ملف الطالب: حضوره ونسبه وتسميعه وسبره', tag='الطلاب')
def student_detail(request, auth, student_id):
    student, error = _get_student(auth, student_id)
    if error:
        return error
    recs = list(Attendance.objects.filter(student=student).order_by('-date').values_list('date', 'status'))
    counts = {k: sum(1 for _, st in recs if st == k) for k in ('present', 'late', 'excused', 'absent')}
    today = timezone.localdate()
    sabr = views._student_sabr_stats(student) if auth.has('sabr.read') else None
    recitation = views._student_recitation_stats(student)
    last_page = T._last_pages([student.id]).get(student.id)
    return _ok(
        student=_student_row(student, auth.has('students.contacts')),
        attendance={**counts, 'total': len(recs), 'rate_30': views._rate_from_records(recs, 30),
                    'rate_90': views._rate_from_records(recs, 90),
                    'recent': [{'date': d.isoformat(), 'status': st} for d, st in recs[:30]]},
        month=_safe(views._student_month_grid(student)),
        recitation={'count': recitation['count'], 'count_30': recitation['count_30'], 'ayahs': recitation['ayahs'],
                    'pages': recitation['pages'], 'days_since_last': recitation['days_since_last'],
                    'last_page': last_page,
                    'recent': [T._recitation_json(r, today) for r in recitation['items'][:10]]},
        sabr=(None if sabr is None else {
            'count': sabr['count'], 'count_90': sabr['count_90'], 'avg_gap': sabr['avg_gap'],
            'days_since_last': sabr['days_since_last'],
            'recent': [views._sabr_item(x, today) for x in sabr['items'][:10]]}),
        courses=[{'id': c.id, 'name': c.name} for c in student.courses.all()],
    )


@route('POST', 'students/<int:student_id>/update/', 'students.edit', 'تعديل بيانات الطالب',
       body={'type': 'object', 'description': 'حقول StudentForm: name, circle, birth_date (سنة), phone, phone_label, phone_alt1, …, notes'},
       tag='الطلاب',
       doc='الأستاذ يعدّل طلاب حلقته ولا ينقلهم (حقل circle مُهمَل).')
def student_update(request, auth, student_id):
    student, error = _get_student(auth, student_id)
    if error:
        return error
    data = _body(request)
    form = StudentForm({k: ('' if v is None else v) for k, v in data.items()}, instance=student)
    if auth.scoped:
        form.fields['circle'].disabled = True
        form.fields['circle'].queryset = Circle.objects.filter(pk=student.circle_id)
    elif 'circle' not in data:
        form.fields['circle'].disabled = True        # لم يُرسَل: لا ننقله ولا نفرغه
    for name in ('name', 'birth_date', 'phone', 'phone_alt1', 'phone_alt2', 'notes'):
        if name not in data:                          # تحديث جزئي: ما لم يُرسَل يبقى كما هو
            form.fields[name].disabled = True
    if not form.is_valid():
        return _err(_form_errors(form))
    form.save()
    views._log_admin_action(shim_request(auth, 'POST'), f'✏️ تعديل طالب (تطبيق): {student.name}')
    return _ok(student=_student_row(Student.objects.select_related('circle').get(pk=student.pk), auth.has('students.contacts')))


def _form_errors(form):
    parts = []
    for field, errs in form.errors.items():
        label = form.fields[field].label if field in form.fields else field
        parts.append(f'{label}: {"، ".join(errs)}')
    return ' | '.join(parts) or 'بيانات غير صالحة.'


# ══════════════════════════════════════════════════════════════
#  التسميع (منطق واجهة الأساتذة نفسه: قواعد الحفظ الجديد والأرباع والسرد)
# ══════════════════════════════════════════════════════════════

@route('GET', 'students/<int:student_id>/recitations/', 'students.read', 'تسميعات طالب',
       params=[{'name': 'limit', 'in': 'query'}], tag='التسميع')
def recitations_of(request, auth, student_id):
    student, error = _get_student(auth, student_id)
    if error:
        return error
    request.GET = request.GET.copy()
    request.GET['student_id'] = str(student_id)
    return _IMPL['student_recitations'](request, auth)


@route('POST', 'recitations/add/', 'recitation.write', 'إضافة تسميع',
       body={'type': 'object', 'required': ['student_id'], 'properties': {
           'student_id': {'type': 'integer'}, 'kind': {'type': 'string', 'enum': ['new', 'review', 'reading']},
           'mode': {'type': 'string', 'enum': ['pages', 'surah']}, 'from_page': {'type': 'integer'},
           'to_page': {'type': 'integer'}, 'fraction': {'type': 'integer', 'enum': [1, 2, 3],
                                                       'description': 'ربع/نصف/ثلاثة أرباع صفحة (لصفحة واحدة)'},
           'surah': {'type': 'integer'}, 'grade': {'type': 'string'},
           'partner_id': {'type': 'integer', 'description': 'مع kind=review فقط'},
           'naqarat': {'type': 'integer', 'description': 'عدد النقرات (0–999)'},
           'raddat': {'type': 'integer', 'description': 'عدد الردّات (0–999)'},
           'date': {'type': 'string', 'format': 'date'}, 'client_uid': {'type': 'string'}}},
       tag='التسميع')
def recitation_add(request, auth):
    return _IMPL['recitation_add'](request, auth)


@route('POST', 'recitations/update/', 'recitation.write', 'تعديل تسميع', body={'type': 'object', 'required': ['id']},
       tag='التسميع')
def recitation_update(request, auth):
    return _IMPL['recitation_update'](request, auth)


@route('POST', 'recitations/delete/', 'recitation.write', 'حذف تسميع (وشقّ السرد المرتبط)',
       body={'type': 'object', 'required': ['id'], 'properties': {'id': {'type': 'integer'}}}, tag='التسميع')
def recitation_delete(request, auth):
    return _IMPL['recitation_delete'](request, auth)


# ══════════════════════════════════════════════════════════════
#  السبر
# ══════════════════════════════════════════════════════════════

def _sabr_date(data):
    raw = str(data.get('date') or '').strip()
    if not raw:
        return timezone.localdate(), None
    try:
        d = datetime.date.fromisoformat(raw)
    except ValueError:
        return None, 'تاريخ غير صالح'
    if d > timezone.localdate():
        return None, 'لا يمكن تسجيل سبر بتاريخ مستقبلي'
    return d, None


@route('GET', 'students/<int:student_id>/sabr/', 'sabr.read', 'سبر طالب: آخر السبر والسجل', tag='السبر')
def sabr_of(request, auth, student_id):
    student, error = _get_student(auth, student_id)
    return error or JsonResponse(views._sabr_payload(student))


_SABR_BODY = {'type': 'object', 'properties': {'date': {'type': 'string', 'format': 'date'},
                                                'notes': {'type': 'string'}}}


@route('POST', 'students/<int:student_id>/sabr/add/', 'sabr.add', 'إضافة سبر لطالب', body=_SABR_BODY, tag='السبر',
       doc='الأستاذ المُمنَح صلاحية السبر يضيف لطلاب حلقاته فقط.')
def sabr_add(request, auth, student_id):
    student, error = _get_student(auth, student_id)
    if error:
        return error
    data = _body(request)
    day, problem = _sabr_date(data)
    if problem:
        return _err(problem)
    Sabr.objects.create(student=student, date=day, notes=str(data.get('notes') or '').strip())
    return JsonResponse(views._sabr_payload(student))


def _sabr_or_error(auth, sabr_id):
    sabr = Sabr.objects.select_related('student', 'student__circle').filter(pk=sabr_id).first()
    if sabr is None:
        return None, _err('السبر غير موجود.', status=404)
    if not roles.can_use_student(auth.user, sabr.student):
        return None, _err('هذا الطالب ليس في حلقاتك.', status=403)
    return sabr, None


@route('POST', 'sabr/<int:sabr_id>/update/', 'sabr.update', 'تعديل سبر', body=_SABR_BODY, tag='السبر')
def sabr_update(request, auth, sabr_id):
    sabr, error = _sabr_or_error(auth, sabr_id)
    if error:
        return error
    data = _body(request)
    day, problem = _sabr_date(data)
    if problem:
        return _err(problem)
    old = sabr.date
    sabr.date = day
    fields = ['date']
    if 'notes' in data:
        sabr.notes = str(data.get('notes') or '').strip()
        fields.append('notes')
    sabr.save(update_fields=fields)
    views._log_admin_action(shim_request(auth), f'✏️ تعديل سبر {sabr.student.name}: {old} ← {day}')
    return JsonResponse(views._sabr_payload(sabr.student))


@route('POST', 'sabr/<int:sabr_id>/delete/', 'sabr.delete', 'حذف سبر', tag='السبر')
def sabr_delete(request, auth, sabr_id):
    sabr, error = _sabr_or_error(auth, sabr_id)
    if error:
        return error
    student = sabr.student
    views._log_admin_action(shim_request(auth), f'🗑 حذف سبر {student.name} بتاريخ {sabr.date}')
    sabr.delete()
    return JsonResponse(views._sabr_payload(student))


# ══════════════════════════════════════════════════════════════
#  الإحصائيات
# ══════════════════════════════════════════════════════════════

@route('GET', 'stats/', 'stats.read', 'إحصائيات الحضور والسبر في فترة (بنفس فلاتر صفحة الإحصائيات)',
       params=[{'name': n, 'in': 'query', 'description': d} for n, d in (
           ('from', 'بداية الفترة'), ('to', 'نهايتها'), ('scope', 'all أو رقم حلقة'), ('who', 'students | staff | both'),
           ('sort', 'الترتيب'), ('age_min', 'أدنى عمر'), ('age_max', 'أعلى عمر'))],
       tag='الإحصائيات')
def stats(request, auth):
    ctx = views._stats_context(shim_request(auth, 'GET', query=request.GET.dict()), paginate=False)
    keep = ('start', 'end', 'today', 'days_span', 'quick_ranges', 'scope', 'who', 'sort', 'age_min', 'age_max',
            'limited_to_circles', 'students_stats', 'staff_stats', 'sabr_stats', 'first_record')
    out = {k: _safe(ctx[k]) for k in keep if k in ctx}
    out['circles'] = [{'id': c.id, 'name': c.name} for c in ctx.get('circles', [])]
    return _ok(**out)


# ══════════════════════════════════════════════════════════════
#  الدورات والأساتذة (قراءة)
# ══════════════════════════════════════════════════════════════

@route('GET', 'teachers/', 'teachers.read', 'الأساتذة (الأستاذ يرى نفسه فقط)', tag='الدورات والأساتذة')
def teachers_list(request, auth):
    qs = Teacher.objects.annotate(circle_count=Count('circles', distinct=True)).order_by('name')
    if auth.scoped:
        qs = qs.filter(pk=auth.teacher.pk)
    show_phone = auth.has('teachers.manage') or auth.scoped
    return _ok(teachers=[{'id': t.id, 'name': t.name, 'circle_count': t.circle_count,
                          **({'phone': t.phone} if show_phone else {})} for t in qs])


# ══════════════════════════════════════════════════════════════
#  الإدارة (إداري ومطوّر + إداري)
# ══════════════════════════════════════════════════════════════

@route('POST', 'students/create/', 'students.manage', 'إضافة طالب (بلا حلقة ⇒ قائمة الانتظار)',
       body={'type': 'object', 'required': ['name'], 'description': 'حقول StudentForm'}, tag='إدارة الطلاب')
def student_create(request, auth):
    data = _body(request)
    form = StudentForm({k: ('' if v is None else v) for k, v in data.items()})
    if not form.is_valid():
        return _err(_form_errors(form))
    student = form.save(commit=False)
    student.waiting_since = timezone.now() if student.circle_id is None else None
    student.save()
    views._log_admin_action(shim_request(auth), f'➕ إضافة طالب (تطبيق): {student.name}')
    return _ok(student=_student_row(student, True), waiting=student.circle_id is None)


@route('POST', 'students/<int:student_id>/withdraw/', 'students.manage', 'فصل طالب (السجل محفوظ)', tag='إدارة الطلاب')
def student_withdraw(request, auth, student_id):
    student, error = _get_student(auth, student_id, cap_scope=False)
    if error:
        return error
    student.withdraw()
    views._log_admin_action(shim_request(auth), f'🚪 فصل طالب (تطبيق): {student.name}')
    return _ok(student_id=student.id)


@route('POST', 'students/reinstate/', 'students.manage', 'إعادة طالب مفصول لحلقة أو للحاوية',
       body={'type': 'object', 'required': ['student_id'], 'properties': {
           'student_id': {'type': 'integer'}, 'circle_id': {'description': 'رقم حلقة أو park'}}},
       tag='إدارة الطلاب')
def student_reinstate(request, auth):
    return call_view(views.withdrawn_student_reinstate, auth, _body(request))


@route('POST', 'students/move/', 'students.manage', 'نقل طالب بين الحلقات',
       body={'type': 'object', 'required': ['student_id'], 'properties': {
           'student_id': {'type': 'integer'}, 'circle_id': {'description': 'رقم حلقة أو park'}}},
       tag='إدارة الطلاب')
def student_move(request, auth):
    return call_view(views.sort_students_move, auth, _body(request))


@route('POST', 'students/waiting/move/', 'students.manage', 'إسناد طالب من قائمة الانتظار إلى حلقة',
       body={'type': 'object', 'required': ['student_id', 'circle_id']}, tag='إدارة الطلاب')
def waiting_move(request, auth):
    return call_view(views.waiting_student_move, auth, _body(request))


@route('GET', 'students/withdrawn/', 'students.manage', 'المفصولون (شكل مختصر)', tag='إدارة الطلاب')
def withdrawn_list(request, auth):
    rows = Student.objects.filter(withdrawn_at__isnull=False).select_related('circle').order_by('-withdrawn_at')[:500]
    return _ok(students=[{'id': s.id, 'name': s.name, 'withdrawn_at': s.withdrawn_at.isoformat(),
                          'reason': s.withdrawn_reason, 'last_circle': s.circle.name if s.circle_id else None}
                         for s in rows])


@route('POST', 'circles/create/', 'circles.manage', 'إضافة حلقة',
       body={'type': 'object', 'required': ['name'], 'description': 'name, teacher, new_teacher_name, description, display_order, whatsapp_group_invite'},
       tag='إدارة الحلقات والأساتذة')
def circle_create(request, auth):
    form = CircleForm({k: ('' if v is None else v) for k, v in _body(request).items()})
    if not form.is_valid():
        return _err(_form_errors(form))
    circle = form.save()
    views._log_admin_action(shim_request(auth), f'➕ إضافة حلقة (تطبيق): {circle.name}')
    return _ok(circle={'id': circle.id, 'name': circle.name})


@route('POST', 'circles/<int:circle_id>/update/', 'circles.manage', 'تعديل حلقة', body={'type': 'object'},
       tag='إدارة الحلقات والأساتذة')
def circle_update(request, auth, circle_id):
    circle = Circle.objects.filter(pk=circle_id).first()
    if circle is None:
        return _err('الحلقة غير موجودة.', status=404)
    data = {'name': circle.name, 'teacher': circle.teacher_id or '', 'description': circle.description,
            'display_order': circle.display_order, 'whatsapp_group_invite': circle.whatsapp_group_invite or ''}
    data.update({k: ('' if v is None else v) for k, v in _body(request).items()})
    form = CircleForm(data, instance=circle)
    if not form.is_valid():
        return _err(_form_errors(form))
    form.save()
    views._log_admin_action(shim_request(auth), f'✏️ تعديل حلقة (تطبيق): {circle.name}')
    return _ok(circle={'id': circle.id, 'name': circle.name})


@route('POST', 'circles/<int:circle_id>/delete/', 'circles.manage',
       'حذف حلقة (طلابها يبقون بلا حلقة وسجلاتهم محفوظة)', tag='إدارة الحلقات والأساتذة')
def circle_delete(request, auth, circle_id):
    circle = Circle.objects.filter(pk=circle_id).first()
    if circle is None:
        return _err('الحلقة غير موجودة.', status=404)
    name = circle.name
    moved = circle.students.update(circle=None)
    circle.delete()
    views._log_admin_action(shim_request(auth), f'🗑 حذف حلقة (تطبيق): {name} (طلابها {moved} بلا حلقة)')
    return _ok(deleted=circle_id, students_unassigned=moved)


@route('POST', 'circles/reorder/', 'circles.manage', 'ترتيب عرض الحلقات',
       body={'type': 'object', 'required': ['order'], 'properties': {'order': {'type': 'array', 'items': {'type': 'integer'}}}},
       tag='إدارة الحلقات والأساتذة')
def circles_reorder(request, auth):
    return call_view(views.circles_reorder, auth, _body(request))


@route('POST', 'circles/<int:circle_id>/teacher/', 'circles.manage', 'ربط أستاذ بحلقة (دائم أو بديل ليوم)',
       body={'type': 'object', 'properties': {'teacher_id': {'type': 'integer'}, 'mode': {'type': 'string'},
                                              'date': {'type': 'string'}, 'new_teacher_name': {'type': 'string'}}},
       tag='إدارة الحلقات والأساتذة')
def circle_teacher(request, auth, circle_id):
    data = dict(_body(request), circle_id=circle_id)
    return call_view(views.teacher_link_set, auth, data)


@route('POST', 'teachers/create/', 'teachers.manage', 'إضافة أستاذ',
       body={'type': 'object', 'required': ['name'], 'properties': {'name': {'type': 'string'}, 'phone': {'type': 'string'}}},
       tag='إدارة الحلقات والأساتذة')
def teacher_create(request, auth):
    form = TeacherForm({k: ('' if v is None else v) for k, v in _body(request).items()})
    if not form.is_valid():
        return _err(_form_errors(form))
    teacher = form.save()
    views._log_admin_action(shim_request(auth), f'➕ إضافة أستاذ (تطبيق): {teacher.name}')
    return _ok(teacher={'id': teacher.id, 'name': teacher.name})


@route('POST', 'teachers/<int:teacher_id>/update/', 'teachers.manage', 'تعديل أستاذ', body={'type': 'object'},
       tag='إدارة الحلقات والأساتذة')
def teacher_update(request, auth, teacher_id):
    teacher = Teacher.objects.filter(pk=teacher_id).first()
    if teacher is None:
        return _err('الأستاذ غير موجود.', status=404)
    data = {'name': teacher.name, 'phone': teacher.phone or ''}
    data.update({k: ('' if v is None else v) for k, v in _body(request).items()})
    form = TeacherForm(data, instance=teacher)
    if not form.is_valid():
        return _err(_form_errors(form))
    form.save()
    return _ok(teacher={'id': teacher.id, 'name': teacher.name})


@route('POST', 'teachers/<int:teacher_id>/delete/', 'teachers.manage',
       'حذف أستاذ (لا يُحذف إن كان مرتبطاً بحلقة أو دورة)', tag='إدارة الحلقات والأساتذة')
def teacher_delete(request, auth, teacher_id):
    teacher = Teacher.objects.filter(pk=teacher_id).first()
    if teacher is None:
        return _err('الأستاذ غير موجود.', status=404)
    if teacher.circles.exists() or teacher.courses.exists():
        return _err(f'لا يمكن حذف «{teacher.name}» لأنه مرتبط بحلقة أو دورة.', status=409)
    name = teacher.name
    teacher.delete()
    views._log_admin_action(shim_request(auth), f'🗑 حذف أستاذ (تطبيق): {name}')
    return _ok(deleted=teacher_id)


@route('POST', 'courses/create/', 'courses.manage', 'إضافة دورة', body={'type': 'object', 'required': ['name']},
       tag='إدارة الحلقات والأساتذة')
def course_create(request, auth):
    form = CourseForm({k: ('' if v is None else v) for k, v in _body(request).items()})
    if not form.is_valid():
        return _err(_form_errors(form))
    course = form.save()
    return _ok(course={'id': course.id, 'name': course.name})


# ══════════════════════════════════════════════════════════════
#  المساعد الإحصائي (الإداريون)
# ══════════════════════════════════════════════════════════════

@route('POST', 'assistant/ask/', 'assistant.use', 'سؤال بالعربية ⇒ جدول أو رقم أو رسم أو جواب نصي (أو سؤال توضيح)',
       body={'type': 'object', 'required': ['question'], 'properties': {'question': {'type': 'string'}}},
       tag='المساعد الإحصائي',
       doc='أنواع الرد: (1) نتيجة: `result` فيها `columns` و`rows` و`summary` و`view` (table | number | bar | line | pie) '
           'و`answer_text` اختياري (شرح نصي)، مع `spec` (للتصدير وإعادة التشغيل) و`warnings` و`assumptions` اختيارياً. '
           '`spec.mode = query` ⇒ استعلام عام على أي كيان (`assistant/entities/`)، وغيره ⇒ إحصائيات الحضور. '
           '(2) `kind = text` ⇒ جواب مباشر في `result.answer_text` بلا `spec`. '
           '(3) `kind = clarify` ⇒ `clarify.question` و`clarify.options`؛ اعرض الخيارات وأعد السؤال مع الخيار المختار. '
           '(4) `ok = false` مع `code` (unsupported | invalid | rate | no_key | …).')
def assistant_ask(request, auth):
    return call_view(views.stats_assistant_ask, auth, _body(request))


@route('POST', 'assistant/run/', 'assistant.use', 'تنفيذ مواصفة جاهزة (البناء اليدوي أو إعادة تشغيل من السجلّ) بلا ذكاء اصطناعي',
       body={'type': 'object', 'required': ['spec'], 'description': 'spec: مواصفة المساعد — إحصائيات الحضور (subject, group_by, metrics, filters, …) أو استعلام عام (`mode: query`, `entity`, …)؛ نصاً JSON أو كائناً'},
       tag='المساعد الإحصائي')
def assistant_run(request, auth):
    data = _body(request)
    spec = data.get('spec')
    return call_view(views.stats_assistant_run, auth, {'spec': spec if isinstance(spec, str) else json.dumps(spec or {})})


@route('GET', 'assistant/entities/', 'assistant.use', 'كتالوج الكيانات والحقول والفترات التي يفهمها المساعد',
       tag='المساعد الإحصائي',
       doc='لكل كيان: حقوله وأنواعها والعمليات المسموحة والقيم المتاحة؛ مع مفاتيح الفترات (`period`) وتجميعات التاريخ والدوال.')
def assistant_entities(request, auth):
    from . import ai_entities
    return JsonResponse({'ok': True, 'catalog': ai_entities.ui_catalog()}, json_dumps_params={'ensure_ascii': False})


@route('GET', 'assistant/failures/', 'assistant.use', 'الأسئلة التي لم يُجِب عنها المساعد (آخر 90 يوماً) مرتّبة بالتكرار',
       tag='المساعد الإحصائي')
def assistant_failures(request, auth):
    return _ok(rows=views.assistant_failure_rows())


@route('GET', 'assistant/meta/', 'assistant.use', 'حقول الفلاتر والعمليات والمقاييس المتاحة للبناء اليدوي',
       tag='المساعد الإحصائي')
def assistant_meta(request, auth):
    from . import ai_query
    circles = [{'id': c.id, 'name': c.name} for c in Circle.objects.order_by('display_order', 'name')]
    return JsonResponse({'ok': True, 'meta': ai_query.ui_meta(circles)}, json_dumps_params={'ensure_ascii': False})


# ══════════════════════════════════════════════════════════════
#  حسابات الأساتذة (المطوّر فقط، كما في الموقع)
# ══════════════════════════════════════════════════════════════

def _account_json(a):
    return {'id': a.id, 'username': a.user.get_username(), 'active': a.user.is_active,
            'teacher': {'id': a.teacher_id, 'name': a.teacher.name}, 'can_add_sabr': a.can_add_sabr,
            'circles': [c.name for c in a.teacher.circles.order_by('display_order', 'name')]}


@route('GET', 'accounts/teachers/', 'accounts.manage', 'حسابات الأساتذة وصلاحياتهم', tag='الحسابات (المطوّر)')
def accounts_list(request, auth):
    rows = TeacherAccount.objects.select_related('user', 'teacher').order_by('teacher__name')
    return _ok(accounts=[_account_json(a) for a in rows])


@route('POST', 'accounts/teachers/<int:account_id>/sabr/', 'accounts.manage',
       'منح/سحب صلاحية إضافة السبر لأستاذ',
       body={'type': 'object', 'required': ['enabled'], 'properties': {'enabled': {'type': 'boolean'}}},
       tag='الحسابات (المطوّر)')
def account_sabr(request, auth, account_id):
    acc = TeacherAccount.objects.select_related('user', 'teacher').filter(pk=account_id).first()
    if acc is None:
        return _err('الحساب غير موجود.', status=404)
    enabled = _body(request).get('enabled')
    if not isinstance(enabled, bool):
        return _err('أرسل enabled: true أو false.')
    acc.can_add_sabr = enabled
    acc.save(update_fields=['can_add_sabr'])
    views._log_admin_action(shim_request(auth), f'📝 صلاحية السبر لـ {acc.user.get_username()}: ' + ('مفعّلة' if enabled else 'ملغاة'))
    return _ok(account=_account_json(acc))


@route('POST', 'accounts/teachers/<int:account_id>/active/', 'accounts.manage', 'تفعيل/تعطيل حساب أستاذ',
       body={'type': 'object', 'required': ['enabled'], 'properties': {'enabled': {'type': 'boolean'}}},
       tag='الحسابات (المطوّر)')
def account_active(request, auth, account_id):
    acc = TeacherAccount.objects.select_related('user', 'teacher').filter(pk=account_id).first()
    if acc is None:
        return _err('الحساب غير موجود.', status=404)
    enabled = _body(request).get('enabled')
    if not isinstance(enabled, bool):
        return _err('أرسل enabled: true أو false.')
    acc.user.is_active = enabled
    acc.user.save(update_fields=['is_active'])
    return _ok(account=_account_json(acc))


@route('POST', 'accounts/teachers/<int:account_id>/password/', 'accounts.manage', 'تغيير كلمة مرور حساب أستاذ',
       body={'type': 'object', 'required': ['password'], 'properties': {'password': {'type': 'string'}}},
       tag='الحسابات (المطوّر)')
def account_password(request, auth, account_id):
    acc = TeacherAccount.objects.select_related('user', 'teacher').filter(pk=account_id).first()
    if acc is None:
        return _err('الحساب غير موجود.', status=404)
    password = str(_body(request).get('password') or '')
    problem = _password_problem(password, acc.user)
    if problem:
        return _err(problem)
    acc.user.set_password(password)
    acc.user.save(update_fields=['password'])           # تغييرها يُسقط توكنات الحساب القديمة
    views._log_admin_action(shim_request(auth), f'🔑 تغيير كلمة مرور (تطبيق): {acc.user.get_username()}')
    return _ok()


# ══════════════════════════════════════════════════════════════
#  أدوات المطوّر (إداري ومطوّر فقط) — نفس دوال صفحة المطوّر
# ══════════════════════════════════════════════════════════════

@route('GET', 'developer/schema/', 'developer.tools', 'حالة الترحيلات والمخطط', tag='المطوّر')
def developer_schema(request, auth):
    from . import schema_guard
    return _ok(schema=_safe(schema_guard.schema_status()))


@route('POST', 'developer/migrate/', 'developer.tools', 'تطبيق الترحيلات المعلّقة', tag='المطوّر')
def developer_migrate(request, auth):
    return call_view(views.developer_run_migrations, auth)


@route('POST', 'developer/cache/refresh/', 'developer.tools', 'تحديث الكاش', tag='المطوّر')
def developer_cache(request, auth):
    return call_view(views.developer_cache_refresh, auth)


@route('POST', 'developer/ai/save/', 'developer.tools', 'حفظ إعدادات المساعد (البرومت)',
       body={'type': 'object', 'properties': {'prompt': {'type': 'string'}, 'reset_prompt': {'type': 'boolean'}}},
       tag='المطوّر')
def developer_ai_save(request, auth):
    return call_view(views.developer_ai_save, auth, _body(request))


@route('POST', 'developer/ai/test/', 'developer.tools', 'اختبار اتصال الذكاء الاصطناعي', tag='المطوّر')
def developer_ai_test(request, auth):
    return call_view(views.developer_ai_test, auth, _body(request))


@route('POST', 'developer/backup/telegram/', 'backup.send', 'إرسال نسخة احتياطية إلى تلغرام', tag='المطوّر')
def developer_backup(request, auth):
    return call_view(views.send_all_data_telegram, auth)



# ══════════════════════════════════════════════════════════════
#  الدورات (عرض + حضور + إدارة)
# ══════════════════════════════════════════════════════════════

def _own_course(auth, course_id):
    return views._own_courses(auth.user, Course.objects.prefetch_related('teachers')).filter(pk=course_id).first()


@route('GET', 'courses/', 'courses.read', 'الدورات وبطاقاتها (عدد الطلاب ونسبة حضور اليوم وحالة التسجيل)',
       tag='الدورات')
def courses(request, auth):
    today = timezone.localdate()
    _qs, cards = views._course_cards(auth.user, today)
    return _ok(today=today.isoformat(), courses=[{
        'id': c['course'].id, 'name': c['course'].name, 'description': c['course'].description,
        'student_count': c['student_count'], 'today_rate': c['today_rate'], 'status': c['card_status'],
        'teachers': [{'id': t.id, 'name': t.name} for t in c['course'].teachers.all()]} for c in cards])


@route('GET', 'courses/<int:course_id>/', 'courses.read', 'دورة: طلابها وحالة حضور يوم وأساتذتها',
       params=[{'name': 'date', 'in': 'query', 'description': 'YYYY-MM-DD (الافتراضي اليوم)'}], tag='الدورات')
def course_detail(request, auth, course_id):
    course = _own_course(auth, course_id)
    if course is None:
        return _err('الدورة غير موجودة أو ليست من دوراتك.', status=404)
    raw = request.GET.get('date')
    day = _date(raw) if raw else timezone.localdate()
    if day is None:
        return _err('صيغة التاريخ غير صحيحة (YYYY-MM-DD).')
    from .models import CourseAttendance, CourseTeacherAttendance
    students = list(course.current_students().select_related('circle').order_by('name'))
    status = dict(CourseAttendance.objects.filter(course=course, date=day).values_list('student_id', 'status'))
    history = views._attendance_history(CourseAttendance, {'course': course}, [s.id for s in students], day)
    t_status = dict(CourseTeacherAttendance.objects.filter(course=course, date=day).values_list('teacher_id', 'status'))
    counts = {k: sum(1 for s in students if status.get(s.id) == k) for k in ('present', 'late', 'excused', 'absent')}
    return _ok(
        date=day.isoformat(),
        course={'id': course.id, 'name': course.name, 'description': course.description},
        students=[{'id': s.id, 'name': s.name, 'circle': s.circle.name if s.circle_id else None,
                   'status': status.get(s.id), 'history': history.get(s.id)} for s in students],
        teachers=[{'id': t.id, 'name': t.name, 'status': t_status.get(t.id)} for t in course.teachers.all()],
        counts=counts, rate_30d=course.attendance_rate(30))


@route('POST', 'courses/<int:course_id>/attendance/', 'courses.attendance', 'حفظ حضور طالب أو أستاذ في دورة',
       body={'type': 'object', 'required': ['date', 'entity_id', 'status'], 'properties': {
           'date': {'type': 'string', 'format': 'date'}, 'kind': {'type': 'string', 'enum': ['student', 'teacher']},
           'entity_id': {'type': 'integer'}, 'status': {'type': 'string', 'enum': ['present', 'late', 'excused', 'absent']}}},
       tag='الدورات')
def course_attendance(request, auth, course_id):
    if _own_course(auth, course_id) is None:
        return _err('الدورة غير موجودة أو ليست من دوراتك.', status=404)
    return call_view(views.save_course_attendance, auth, _body(request), args=(course_id,))


@route('POST', 'courses/<int:course_id>/update/', 'courses.manage', 'تعديل دورة (ما لم يُرسل يبقى كما هو)',
       body={'type': 'object', 'description': 'name, description, teachers: [ids], students: [ids], new_teacher_name'},
       tag='الدورات')
def course_update(request, auth, course_id):
    course = Course.objects.filter(pk=course_id).first()
    if course is None:
        return _err('الدورة غير موجودة.', status=404)
    data = {'name': course.name, 'description': course.description,
            'teachers': list(course.teachers.values_list('pk', flat=True)),
            'students': list(course.current_students().values_list('pk', flat=True))}
    data.update({k: ('' if v is None else v) for k, v in _body(request).items()})
    form = CourseForm(data, instance=course)
    if not form.is_valid():
        return _err(_form_errors(form))
    form.save()
    views._log_admin_action(shim_request(auth), f'✏️ تعديل دورة (تطبيق): {course.name}')
    return _ok(course={'id': course.id, 'name': course.name})


@route('POST', 'courses/<int:course_id>/delete/', 'courses.manage', 'حذف دورة وسجلات حضورها', tag='الدورات')
def course_delete(request, auth, course_id):
    course = Course.objects.filter(pk=course_id).first()
    if course is None:
        return _err('الدورة غير موجودة.', status=404)
    name = course.name
    course.delete()
    views._log_admin_action(shim_request(auth), f'🗑 حذف دورة (تطبيق): {name}')
    return _ok(deleted=course_id)


# ══════════════════════════════════════════════════════════════
#  الأساتذة: التفقد العام وملف الأستاذ
# ══════════════════════════════════════════════════════════════

@route('GET', 'teachers/daily/', 'teachers.attendance', 'الأساتذة غير المرتبطين بحلقة/دورة وتفقّد يوم',
       params=[{'name': 'date', 'in': 'query'}], tag='الدورات والأساتذة')
def teachers_daily(request, auth):
    raw = request.GET.get('date')
    day = _date(raw) if raw else timezone.localdate()
    if day is None:
        return _err('صيغة التاريخ غير صحيحة (YYYY-MM-DD).')
    from .models import TeacherDailyAttendance
    free = cache_utils.free_teachers()
    status = dict(TeacherDailyAttendance.objects.filter(date=day, teacher_id__in=[t['id'] for t in free])
                  .values_list('teacher_id', 'status'))
    return _ok(date=day.isoformat(), teachers=[{'id': t['id'], 'name': t['name'], 'status': status.get(t['id'])}
                                               for t in free])


@route('POST', 'teachers/daily/save/', 'teachers.attendance', 'حفظ تفقّد أستاذ (يُزامَن مع حلقاته ودوراته إن وُجدت)',
       body={'type': 'object', 'required': ['date', 'entity_id', 'status'], 'properties': {
           'date': {'type': 'string', 'format': 'date'}, 'entity_id': {'type': 'integer'},
           'status': {'type': 'string', 'enum': ['present', 'late', 'excused', 'absent']}}},
       tag='الدورات والأساتذة')
def teachers_daily_save(request, auth):
    return call_view(views.save_teacher_attendance_general, auth, _body(request))


@route('GET', 'teachers/<int:teacher_id>/profile/', 'teachers.read', 'ملف أستاذ: حضوره من كل المصادر (الأستاذ يرى ملفه فقط)',
       params=[{'name': 'limit', 'in': 'query'}, {'name': 'offset', 'in': 'query'}], tag='الدورات والأساتذة')
def teacher_profile(request, auth, teacher_id):
    if auth.scoped and auth.teacher.id != teacher_id:
        return _err('يطّلع الأستاذ على ملفه فقط.', status=403)
    teacher = Teacher.objects.filter(pk=teacher_id).first()
    if teacher is None:
        return _err('الأستاذ غير موجود.', status=404)
    data = views._teacher_profile_data(teacher)
    limit = max(1, min(_int(request.GET.get('limit'), 30), 200))
    offset = max(0, _int(request.GET.get('offset'), 0))
    rows = data['combined']
    return _ok(teacher={'id': teacher.id, 'name': teacher.name},
               stats=data['stats'], monthly=_safe(data['monthly']), monthly_total=_safe(data['monthly_total']),
               total=len(rows), limit=limit, offset=offset,
               records=[{'date': r['date'].isoformat(), 'status': r['status'], 'source': r['source']}
                        for r in rows[offset:offset + limit]],
               circles=[{'id': c.id, 'name': c.name} for c in teacher.circles.all()],
               courses=[{'id': c.id, 'name': c.name} for c in teacher.courses.all()])


# ══════════════════════════════════════════════════════════════
#  إنشاء الحسابات وربطها (المطوّر للأساتذة، والإداريون للمشاهدين)
# ══════════════════════════════════════════════════════════════

def _password_problem(password, user=None):
    """يطبّق AUTH_PASSWORD_VALIDATORS نفسها (الطول، الشائعة، الأرقام فقط…). يعيد نص المشكلة أو None."""
    from django.contrib.auth import password_validation
    from django.core.exceptions import ValidationError
    if not password:
        return 'كلمة المرور مطلوبة.'
    try:
        password_validation.validate_password(password, user=user)
    except ValidationError as exc:
        return ' '.join(exc.messages)
    return None


@route('GET', 'accounts/teachers/options/', 'accounts.manage',
       'خيارات الربط: حسابات حرّة وأساتذة بلا حساب', tag='الحسابات (المطوّر)')
def accounts_options(request, auth):
    linked_users = TeacherAccount.objects.values_list('user_id', flat=True)
    linked_teachers = TeacherAccount.objects.values_list('teacher_id', flat=True)
    free_users = User.objects.filter(is_superuser=False).exclude(pk__in=linked_users).order_by('username')
    return _ok(free_users=[{'id': u.id, 'username': u.username} for u in free_users],
               teachers_without=[{'id': t.id, 'name': t.name} for t in Teacher.objects.exclude(pk__in=linked_teachers).order_by('name')])


@route('POST', 'accounts/teachers/create/', 'accounts.manage', 'إنشاء حساب أستاذ وربطه به',
       body={'type': 'object', 'required': ['teacher_id', 'username', 'password'], 'properties': {
           'teacher_id': {'type': 'integer'}, 'username': {'type': 'string'}, 'password': {'type': 'string'},
           'can_add_sabr': {'type': 'boolean'}}},
       tag='الحسابات (المطوّر)')
def account_create(request, auth):
    from django.contrib.auth.models import Group
    data = _body(request)
    teacher = Teacher.objects.filter(pk=_int(data.get('teacher_id'))).first()
    username = str(data.get('username') or '').strip()
    password = str(data.get('password') or '')
    if teacher is None:
        return _err('اختر الأستاذ أولاً.')
    if not username:
        return _err('اسم المستخدم مطلوب.')
    if User.objects.filter(username=username).exists():
        return _err(f'اسم المستخدم «{username}» مستخدم بالفعل.', status=409)
    if TeacherAccount.objects.filter(teacher=teacher).exists():
        return _err(f'للأستاذ «{teacher.name}» حساب مربوط بالفعل — افكّ الربط أولاً.', status=409)
    problem = _password_problem(password, User(username=username))
    if problem:
        return _err(problem)
    with transaction.atomic():
        user = User.objects.create_user(username=username, password=password)
        user.groups.add(Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0])
        acc = TeacherAccount.objects.create(user=user, teacher=teacher, can_add_sabr=bool(data.get('can_add_sabr')))
    views._log_admin_action(shim_request(auth), f'👤 حساب أستاذ جديد (تطبيق): {username} ← {teacher.name}')
    return _ok(account=_account_json(acc))


@route('POST', 'accounts/teachers/link/', 'accounts.manage', 'ربط حساب موجود بأستاذ',
       body={'type': 'object', 'required': ['user_id', 'teacher_id']}, tag='الحسابات (المطوّر)')
def account_link(request, auth):
    from django.contrib.auth.models import Group
    data = _body(request)
    user = User.objects.filter(pk=_int(data.get('user_id'))).first()
    teacher = Teacher.objects.filter(pk=_int(data.get('teacher_id'))).first()
    if not (user and teacher):
        return _err('اختر الحساب والأستاذ.')
    if user.is_superuser:
        return _err('حساب المدير العام يرى كل الحلقات ولا يُربط بأستاذ.')
    if TeacherAccount.objects.filter(user=user).exists():
        return _err('هذا الحساب مربوط بأستاذ بالفعل — افكّ الربط أولاً.', status=409)
    if TeacherAccount.objects.filter(teacher=teacher).exists():
        return _err(f'للأستاذ «{teacher.name}» حساب مربوط بالفعل.', status=409)
    user.groups.add(Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0])
    acc = TeacherAccount.objects.create(user=user, teacher=teacher)
    views._log_admin_action(shim_request(auth), f'🔗 ربط حساب (تطبيق): {user.get_username()} ← {teacher.name}')
    return _ok(account=_account_json(acc))


@route('POST', 'accounts/teachers/<int:account_id>/unlink/', 'accounts.manage',
       'فكّ ربط حساب أستاذ (يبقى الحساب بلا وصول حتى يُربط من جديد)', tag='الحسابات (المطوّر)')
def account_unlink(request, auth, account_id):
    from django.contrib.auth.models import Group
    acc = TeacherAccount.objects.select_related('user', 'teacher').filter(pk=account_id).first()
    if acc is None:
        return _err('الحساب غير موجود.', status=404)
    who, name = acc.user.get_username(), acc.teacher.name
    acc.user.groups.add(Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0])
    acc.delete()
    views._log_admin_action(shim_request(auth), f'✂️ فكّ ربط حساب (تطبيق): {who} ← {name}')
    return _ok(unlinked=account_id)


@route('GET', 'accounts/viewers/', 'viewers.manage', 'حسابات المشاهدين', tag='الحسابات')
def viewers_list(request, auth):
    return _ok(viewers=[{'id': u.id, 'username': u.username, 'active': u.is_active}
                        for u in views._viewer_users().order_by('username')])


@route('POST', 'accounts/viewers/create/', 'viewers.manage', 'إنشاء حساب مشاهد (إحصائيات وسبر)',
       body={'type': 'object', 'required': ['username', 'password']}, tag='الحسابات')
def viewer_create(request, auth):
    from django.contrib.auth.models import Group
    from .forms import ViewerAccountForm
    form = ViewerAccountForm(_body(request))
    if not form.is_valid():
        return _err(_form_errors(form))
    user = User.objects.create_user(username=form.cleaned_data['username'], password=form.cleaned_data['password'])
    user.groups.add(Group.objects.get_or_create(name=roles.VIEWER_GROUP)[0])
    views._log_admin_action(shim_request(auth), f'👁 إنشاء حساب مشاهد (تطبيق): {user.username}')
    return _ok(viewer={'id': user.id, 'username': user.username})


@route('POST', 'accounts/viewers/<int:user_id>/delete/', 'viewers.manage', 'حذف حساب مشاهد', tag='الحسابات')
def viewer_delete(request, auth, user_id):
    user = views._viewer_users().filter(pk=user_id).first()
    if user is None:
        return _err('الحساب غير موجود.', status=404)
    name = user.username
    user.delete()
    views._log_admin_action(shim_request(auth), f'🗑 حذف حساب مشاهد (تطبيق): {name}')
    return _ok(deleted=user_id)


# ══════════════════════════════════════════════════════════════
#  مجموعات واتساب (WAHA): ضبط الروابط وفحص العضوية
# ══════════════════════════════════════════════════════════════

@route('GET', 'whatsapp/groups/', 'phones.manage', 'روابط المجموعات: العامة وحلقاتها', tag='واتساب')
def wa_groups(request, auth):
    from . import group_views
    cfg = group_views._general()
    return _ok(general_invite=cfg.general_invite if cfg else '',
               circles=[{'id': c.id, 'name': c.name, 'invite': c.whatsapp_group_invite or ''}
                        for c in Circle.objects.order_by('display_order', 'name')])


@route('POST', 'whatsapp/groups/general/', 'phones.manage', 'حفظ رابط المجموعة العامة (يُتحقق من صيغته)',
       body={'type': 'object', 'required': ['general_invite'], 'properties': {'general_invite': {'type': 'string'}}},
       tag='واتساب', doc='رابط حلقة بعينها يُحفظ عبر `circles/{id}/update/` بالحقل whatsapp_group_invite.')
def wa_general(request, auth):
    from django.core.exceptions import ValidationError
    from .models import WhatsAppGroupSettings
    from .whatsapp_groups import validate_invite_link
    invite = str(_body(request).get('general_invite') or '').strip()
    try:
        validate_invite_link(invite)
    except ValidationError as exc:
        return _err(' '.join(exc.messages))
    WhatsAppGroupSettings.objects.update_or_create(pk=1, defaults={'general_invite': invite})
    return _ok(general_invite=invite)


@route('POST', 'whatsapp/groups/check/', 'phones.manage',
       'فحص عضوية مجموعة (أو كل المجموعات) عبر WAHA مع سبب الفشل بدقة إن تعذّر',
       body={'type': 'object', 'properties': {'circle_id': {'type': 'integer'}}}, tag='واتساب',
       doc='لا يرسل أي رسالة. يستعمل طلب WAHA واحداً `/groups` لكل المجموعات. النتائج تُحفظ مؤقتاً خمس دقائق '
           'وتُقرأ من `whatsapp/groups/status/`. `complete=false` ⇒ في المجموعة أعضاء بلا رقم ظاهر (@lid) فلا يُجزم بالغياب.')
def wa_check(request, auth):
    from django.core.cache import caches
    from . import group_views
    from .whatsapp_groups import GroupLookupError, fetch_groups
    circle_id = _int(_body(request).get('circle_id'))
    circles = Circle.objects.filter(pk=circle_id) if circle_id else Circle.objects.all()
    if circle_id and not circles.exists():
        return _err('الحلقة غير موجودة.', status=404)
    cfg = group_views._general()
    targets = {}                                                    # الرابط ⇒ الاسم الظاهر
    for c in circles.exclude(whatsapp_group_invite=''):
        targets[c.whatsapp_group_invite] = f'حلقة {c.name}'
    if cfg and cfg.general_invite:
        targets[cfg.general_invite] = 'المجموعة العامة'
    if not targets:
        return _err('لم يُضبط أي رابط مجموعة؛ أضف الروابط أولاً.')
    for invite in targets:
        caches['memory'].delete(group_views._key(invite))
    outcomes = fetch_groups(list(targets))                          # طلب `/groups` واحد لكل الروابط
    results = []
    for invite, label in targets.items():
        data = outcomes.get(invite)
        if data is None or isinstance(data, GroupLookupError):
            results.append({'group': label, 'ok': False, 'error': str(data or 'تعذّر الفحص.')})
        else:
            caches['memory'].set(group_views._key(invite), data, 300)
            results.append({'group': label, 'ok': True, 'complete': bool(data.get('complete', False)),
                            'members_known': len(data['numbers'])})
    return _ok(results=results)


@route('GET', 'whatsapp/groups/status/', 'phones.manage', 'حالة عضوية كل طالب في مجموعة حلقته والعامة (من آخر فحص)',
       params=[{'name': 'circle_id', 'in': 'query'}], tag='واتساب')
def wa_status(request, auth):
    from . import group_views
    qs = Student.objects.filter(circle__isnull=False, withdrawn_at__isnull=True, parked_at__isnull=True,
                                waiting_since__isnull=True).select_related('circle').prefetch_related('extra_phones')
    circle_id = _int(request.GET.get('circle_id'))
    if circle_id:
        qs = qs.filter(circle_id=circle_id)
    rows = group_views.group_rows(list(qs.order_by('circle__name', 'name')))
    return _ok(rows=[{'student': {'id': r['student'].id, 'name': r['student'].name,
                                  'circle': r['student'].circle.name},
                      'general': _safe(r['general']), 'circle_group': _safe(r['circle_status'])} for r in rows])


# ══════════════════════════════════════════════════════════════
#  أرقام الطالب (معاينة ثم تأكيد) — نفس منطق صفحة «أرقام الطالب» في الموقع
# ══════════════════════════════════════════════════════════════

def _contacts_student(auth, student_id):
    """الطالب + (ردّ خطأ) بعد فحص القدرة والنطاق؛ الأستاذ يصل لطلاب حلقاته فقط."""
    if not auth.has('students.contacts'):
        return None, _err('هذه العملية غير متاحة لدورك (%s).' % P.ROLE_LABELS[auth.role], status=403)
    return _get_student(auth, student_id)


@route('GET', 'students/<int:student_id>/phones/', 'students.contacts',
       'أرقام الطالب كلها بترتيب أولوياتها (الأساسي والاحتياطي والإضافية)', tag='الطلاب',
       doc='كل رقم: `key` (`primary` | `alt1` | `alt2` | `extra:<id>`) والصفة والرقم وصيغة واتساب. '
           'تُستعمل `key` في عمليات التعديل والحذف والترتيب.')
def student_phones(request, auth, student_id):
    student, error = _contacts_student(auth, student_id)
    if error:
        return error
    return _ok(student={'id': student.id, 'name': student.name}, phones=student.phone_entries())


@route('POST', 'students/<int:student_id>/phones/preview/', 'students.edit',
       'معاينة تغيير في أرقام الطالب (إضافة/تعديل/حذف/ترتيب) — لا يُحفظ شيء',
       body={'type': 'object', 'required': ['action'], 'properties': {
           'action': {'type': 'string', 'enum': ['add', 'edit', 'delete', 'move']},
           'number': {'type': 'string', 'description': 'add/edit'},
           'label': {'type': 'string', 'description': 'add/edit — صفة صاحب الرقم'},
           'priority': {'type': 'integer', 'description': 'add (اختياري) / move — الموضع بدءاً من 1'},
           'key': {'type': 'string', 'description': 'edit/delete/move — من `phones/`'}}},
       tag='الطلاب',
       doc='الخطوة الأولى: يُرجع `description` و`token` صالحاً 30 دقيقة. اعرض الوصف على المستخدم ثم أرسل '
           'الرمز إلى `phones/confirm/`.')
def student_phones_preview(request, auth, student_id):
    from . import contact_ops
    student, error = _contacts_student(auth, student_id)
    if error:
        return error
    try:
        token, description, entries = contact_ops.build_preview(student, auth.user.pk, _body(request))
    except ValueError as exc:
        return _err(str(exc))
    return _ok(token=token, description=description, expires_in=contact_ops.MAX_AGE, phones=entries)


@route('POST', 'students/<int:student_id>/phones/confirm/', 'students.edit',
       'تأكيد تغيير أرقام عُرضت معاينته ⇒ حفظ + إشعار تلغرام',
       body={'type': 'object', 'required': ['token'], 'properties': {'token': {'type': 'string'}}},
       tag='الطلاب',
       doc='409 إن تغيّرت الأرقام منذ المعاينة أو سبق تأكيد الرمز؛ أعد المعاينة.')
def student_phones_confirm(request, auth, student_id):
    from . import contact_ops
    student, error = _contacts_student(auth, student_id)
    if error:
        return error
    token = str(_body(request).get('token') or '')
    try:
        student, detail = contact_ops.apply_confirmed(
            token, auth.user.pk, student.pk,
            may_edit=lambda s: (not auth.scoped) or roles.can_use_student(auth.user, s))
    except contact_ops.ContactConflict as exc:
        return _err(str(exc), status=409)
    except ValueError as exc:
        return _err(str(exc))
    contact_ops.notify(student, detail, auth.user.get_username())
    cache_utils.invalidate_reference()
    return _ok(description=detail, phones=Student.objects.get(pk=student.pk).phone_entries())


@route('POST', 'students/phones/import/', 'phones.manage',
       'استيراد أرقام الطلاب من ملف Excel (الصادر من صفحة أرقام الطلاب)',
       body={'type': 'object', 'required': ['file'], 'properties': {
           'file': {'type': 'string', 'format': 'binary', 'description': 'ملف .xlsx'}}},
       tag='الطلاب', content='multipart/form-data',
       doc='يُحدَّث ما في الخلايا غير الفارغة فقط (للمسح اكتب «-»). المطابقة بالمعرّف ثم الاسم والحلقة. '
           'الحد الأقصى 10 ميغابايت. الإرسال multipart بحقل `file`.')
def students_phones_import(request, auth):
    upload = request.FILES.get('file')
    if not upload:
        return _err('اختر ملف Excel أولاً (الحقل: file).')
    if upload.size > 10 * 1024 * 1024:
        return _err('حجم الملف أكبر من 10 ميغابايت.')
    allowed = list(Circle.objects.values_list('id', flat=True))
    try:
        report, count = views._import_phones_xlsx(upload, allowed)
    except Exception as exc:                          # noqa: BLE001 — رسالة واضحة للمستخدم كما في الموقع
        return _err(f'تعذّر قراءة الملف: {exc}')
    who = auth.user.get_username()
    from .telegram_utils import queue_telegram_line
    for st in Student.objects.filter(pk__in=report['changed_ids']).prefetch_related('extra_phones'):
        summary = '، '.join(f'{e["number"]} ({e["label"] or "بلا صفة"})' for e in st.phone_entries())
        queue_telegram_line(f'📞 تحديث أرقام {st.name} من Excel: {summary or "لا أرقام"}', who=who)
    views._log_admin_action(shim_request(auth, 'POST'), f'📥 استيراد أرقام الطلاب (تطبيق): {count} طالب')
    cache_utils.invalidate_reference()
    cache_utils.invalidate_stats()
    return _ok(updated=report['updated'], skipped=report['skipped'], not_found=report['not_found'],
               lines=report['lines'])


# ══════════════════════════════════════════════════════════════
#  رسائل الغياب عبر واتساب (معاينة المستلمين ثم تأكيد صريح)
# ══════════════════════════════════════════════════════════════

@route('POST', 'whatsapp/absent/preview/', 'phones.manage',
       'معاينة رسائل الغياب: من سيُرسَل إليه وبأي نص — لا يُرسل شيء',
       body={'type': 'object', 'required': ['date', 'message'], 'properties': {
           'date': {'type': 'string', 'description': 'YYYY-MM-DD'},
           'circle_id': {'type': 'integer', 'description': 'اختياري: حلقة واحدة (الافتراضي كل الحلقات)'},
           'message': {'type': 'string', 'description': 'المتغيّرات: {student_name} {circle_name} {date} {week_absences} {month_absences}'}}},
       tag='واتساب',
       doc='يُرجع `people` (الغائبون وأرقامهم و`can_send`) و`token` صالحاً 30 دقيقة. '
           'الإرسال الفعلي في `whatsapp/absent/confirm/`.')
def wa_absent_preview(request, auth):
    from django.core import signing
    from .forms import WhatsAppAbsentForm
    from .whatsapp_utils import normalize_chat_id
    import secrets
    data = _body(request)
    form = WhatsAppAbsentForm({'date': data.get('date') or '', 'circle': data.get('circle_id') or '',
                               'message': data.get('message') or ''})
    if not form.is_valid():
        return _err(_form_errors(form))
    day, circle = form.cleaned_data['date'], form.cleaned_data['circle']
    records = Attendance.objects.filter(
        date=day, status='absent', student__circle__isnull=False,
        student__withdrawn_at__isnull=True, student__parked_at__isnull=True, student__waiting_since__isnull=True,
    ).select_related('student', 'student__circle').prefetch_related('student__extra_phones').order_by(
        'student__circle__name', 'student__name', 'student_id')
    if circle:
        records = records.filter(student__circle=circle)
    people = [{'id': r.student_id, 'name': r.student.name, 'circle': r.student.circle.name,
               'circle_id': r.student.circle_id, 'phones': r.student.phones(), 'entries': r.student.phone_entries(),
               'can_send': any(normalize_chat_id(p) for p in r.student.phones())} for r in records]
    payload = {'user': auth.user.pk, 'date': day.isoformat(), 'circle': circle.pk if circle else None,
               'message': form.cleaned_data['message'], 'people': people, 'nonce': secrets.token_hex(24)}
    return _ok(token=signing.dumps(payload, salt='whatsapp-preview', compress=True), expires_in=1800,
               date=day.isoformat(), circle=({'id': circle.id, 'name': circle.name} if circle else None),
               message=payload['message'],
               people=[{k: v for k, v in p.items() if k != 'entries'} for p in people])


@route('POST', 'whatsapp/absent/confirm/', 'phones.manage',
       'تأكيد المستلمين وبدء الإرسال الفعلي (خيط خلفي، رسالة واحدة في كل مرة)',
       body={'type': 'object', 'required': ['token', 'recipients'], 'properties': {
           'token': {'type': 'string'},
           'recipients': {'type': 'array', 'items': {'type': 'integer'},
                          'description': 'معرّفات الطلاب المختارة من `people` (يجب أن يكون `can_send` صحيحاً)'}}},
       tag='واتساب',
       doc='يعيد فوراً؛ الإرسال يستغرق دقائق ويصل تقريره إلى تلغرام. 409 إن كان هناك إرسال جارٍ أو سبق تأكيد '
           'المعاينة أو تغيّرت بيانات المستلمين.')
def wa_absent_confirm(request, auth):
    import threading
    from django.core import signing
    from django.core.cache import cache
    data = _body(request)
    stale = 'انتهت المعاينة أو تغيرت بيانات المستلمين؛ أعد المعاينة قبل الإرسال.'
    try:
        payload = signing.loads(str(data.get('token') or ''), salt='whatsapp-preview', max_age=1800)
        if payload['user'] != auth.user.pk:
            raise ValueError('wrong user')
        day = datetime.date.fromisoformat(payload['date'])
        selected = {int(pk) for pk in (data.get('recipients') or [])}
        candidates = {int(p['id']): p for p in payload['people']}
        if not selected or not selected.issubset(candidates):
            return _err('اختر مستلمين من قائمة المعاينة.')
        circle = Circle.objects.filter(pk=payload['circle']).first() if payload['circle'] else None
        if payload['circle'] and not circle:
            raise ValueError('circle gone')
        records = Attendance.objects.filter(
            date=day, status='absent', student_id__in=selected, student__circle__isnull=False,
            student__withdrawn_at__isnull=True, student__parked_at__isnull=True, student__waiting_since__isnull=True,
        ).select_related('student', 'student__circle').prefetch_related('student__extra_phones')
        current = {r.student_id: r.student for r in records}
        if set(current) != selected or any(
                not candidates[pk]['can_send'] or current[pk].phones() != candidates[pk]['phones']
                or current[pk].phone_entries() != candidates[pk]['entries']
                or current[pk].name != candidates[pk]['name']
                or current[pk].circle_id != candidates[pk]['circle_id'] for pk in selected):
            raise ValueError('recipients changed')
    except (signing.BadSignature, ValueError, TypeError, KeyError, OverflowError):
        return _err(stale, status=409)
    if not views._WHATSAPP_SEND_LOCK.acquire(blocking=False):
        return _err('هناك عملية إرسال جارية؛ انتظر حتى تنتهي.', status=409)
    key = 'wa-preview-used:' + payload['nonce']
    try:
        if not cache.add(key, 'used', timeout=1800):
            views._WHATSAPP_SEND_LOCK.release()
            return _err('سبق تأكيد هذه المعاينة؛ أنشئ معاينة جديدة.', status=409)
        threading.Thread(target=views._queue_whatsapp_absent_messages,
                         args=(day, circle, payload['message'], sorted(selected),
                               {str(pk): candidates[pk] for pk in selected}),
                         daemon=True).start()
    except Exception:
        cache.delete(key)
        views._WHATSAPP_SEND_LOCK.release()
        raise
    views._log_admin_action(shim_request(auth, 'POST'),
                            f'📤 تأكيد رسائل غياب واتساب (تطبيق): {len(selected)} مستلم')
    return _ok(queued=len(selected), note='بدأ الإرسال في الخلفية؛ سيصل تقرير النتيجة إلى تلغرام.')


# ══════════════════════════════════════════════════════════════
#  نقل البيانات: استيراد Excel الكامل وتصدير/استيراد SQLite (المطوّر)
# ══════════════════════════════════════════════════════════════

@route('POST', 'developer/import/excel/', 'developer.tools',
       'استيراد نسخة Excel كاملة (الصادرة عن النظام) بوضع دمج أو استبدال',
       body={'type': 'object', 'required': ['excel_file'], 'properties': {
           'excel_file': {'type': 'string', 'format': 'binary', 'description': 'ملف .xlsx'},
           'mode': {'type': 'string', 'enum': ['merge', 'replace'], 'description': 'merge (افتراضي) | replace'}}},
       tag='المطوّر', content='multipart/form-data',
       doc='ذرّي: عند أي خطأ يُتراجع عن كل التغييرات. `replace` يستبدل البيانات بالكامل — اطلب تأكيداً من المستخدم أولاً.')
def developer_import_excel(request, auth):
    upload = request.FILES.get('excel_file')
    if not upload:
        return _err('اختر ملف Excel أولاً (الحقل: excel_file).')
    if upload.size > 64 * 1024 * 1024:
        return _err('حجم الملف أكبر من 64 ميغابايت.')
    try:
        import openpyxl
        wb = openpyxl.load_workbook(upload, read_only=True, data_only=True)
    except Exception as exc:                          # noqa: BLE001
        return _err(f'تعذّر قراءة ملف Excel: {exc}')
    from .excel_import import import_workbook
    mode = 'replace' if str(request.POST.get('mode') or '') == 'replace' else 'merge'
    label = 'استبدال كامل' if mode == 'replace' else 'دمج'
    try:
        with transaction.atomic():
            results = import_workbook(wb, mode=mode)
    except Exception as exc:                          # noqa: BLE001
        views._log_admin_action(shim_request(auth, 'POST'), f'❌ فشل استيراد Excel ({label}) (تطبيق): {exc}')
        return _err(f'فشل الاستيراد — تم التراجع عن كل التغييرات: {exc}')
    cache_utils.invalidate_all()
    total = sum(c for _, c in results)
    views._log_admin_action(shim_request(auth, 'POST'), f'📥 استيراد Excel ({label}) (تطبيق): أُضيف {total} سجل')
    return _ok(mode=mode, results=[{'label': n, 'count': c} for n, c in results], total=total)


@route('GET', 'developer/sqlite/export/', 'developer.tools',
       'تنزيل نسخة SQLite كاملة من كل البيانات (ملف .sqlite3)', tag='المطوّر',
       doc='ملف ثنائي مع `Content-Disposition`؛ أعداد السجلات في الترويسة `X-Row-Counts` (JSON).')
def developer_sqlite_export(request, auth):
    return call_view(views.developer_sqlite_export, auth, method='GET')


@route('POST', 'developer/sqlite/import/', 'developer.tools',
       'استيراد ملف SQLite باستبدال الجداول الموجودة فيه (ذرّياً)',
       body={'type': 'object', 'required': ['sqlite_file'], 'properties': {
           'sqlite_file': {'type': 'string', 'format': 'binary', 'description': 'ملف .sqlite3 (حتى 64 ميغابايت)'},
           'force': {'type': 'boolean', 'description': 'تأكيد صريح بعد تحذير الحذف بالتبعية'}}},
       tag='المطوّر', content='multipart/form-data',
       doc='إن كان في الاستيراد حذف بالتبعية لجداول غير موجودة في الملف يُرجع **409** مع `needs_confirm: true` '
           'و`collateral`؛ اعرضها على المستخدم ثم أعد الطلب مع `force=1`. الجداول غير الموجودة في الملف تُترك كما هي.')
def developer_sqlite_import(request, auth):
    from . import sqlite_transfer
    import os
    upload = request.FILES.get('sqlite_file')
    if not upload:
        return _err('اختر ملف SQLite أولاً (الحقل: sqlite_file).')
    if upload.size > 64 * 1024 * 1024:
        return _err('حجم الملف أكبر من 64 ميغابايت.')
    path = sqlite_transfer.temp_backup_path('sqlite3')
    try:
        with open(path, 'wb') as fh:
            for chunk in upload.chunks():
                fh.write(chunk)
        force = str(request.POST.get('force') or '').lower() in ('1', 'true', 'on')
        try:
            counts = sqlite_transfer.import_from_file(path, force=force)
        except ValueError as exc:
            message = str(exc)
            if message.startswith('تحذير'):
                collateral = sqlite_transfer.cascade_impact(set(sqlite_transfer._file_tables(path)))
                return JsonResponse({'ok': False, 'error': message, 'needs_confirm': True,
                                     'collateral': _safe(collateral)}, status=409)
            return _err(message)
        except Exception as exc:                      # noqa: BLE001 — يُتراجع تلقائياً داخل import_from_file
            views._log_admin_action(shim_request(auth, 'POST'), f'❌ فشل استيراد SQLite (تطبيق): {exc}')
            return _err(f'فشل الاستيراد — تم التراجع عن كل التغييرات: {exc}')
    finally:
        if os.path.exists(path):
            os.remove(path)
    cache_utils.invalidate_all()
    total = sum(counts.values())
    views._log_admin_action(shim_request(auth, 'POST'), f'🗄 استيراد SQLite (تطبيق): {total} سجل')
    return _ok(results=counts, total=total)



# ══════════════════════════════════════════════════════════════
#  التصدير (ملفات: CSV / PDF) — نفس تقارير الموقع ونفس نطاق الصلاحية
# ══════════════════════════════════════════════════════════════

@route('GET', 'exports/attendance.csv', 'circles.read', 'تصدير حضور يوم (CSV) لكل الحلقات أو حلقة',
       params=[{'name': 'date', 'in': 'query'}, {'name': 'circle', 'in': 'query', 'description': 'رقم الحلقة'}],
       tag='التصدير')
def export_attendance(request, auth):
    return call_view(views.export_attendance_csv, auth, query=request.GET.dict(), method='GET')


@route('GET', 'exports/course-attendance.csv', 'courses.read', 'تصدير حضور دورة (CSV)',
       params=[{'name': 'course', 'in': 'query', 'required': True, 'description': 'رقم الدورة'}], tag='التصدير')
def export_course_attendance(request, auth):
    if _own_course(auth, _int(request.GET.get('course'))) is None:
        return _err('الدورة غير موجودة أو ليست من دوراتك.', status=404)
    return call_view(views.export_course_attendance_csv, auth, query=request.GET.dict(), method='GET')


@route('GET', 'exports/stats.pdf', 'stats.read', 'تقرير الإحصائيات (PDF) بنفس فلاتر صفحة الإحصائيات',
       params=[{'name': 'from', 'in': 'query'}, {'name': 'to', 'in': 'query'}, {'name': 'scope', 'in': 'query'}],
       tag='التصدير')
def export_stats(request, auth):
    return call_view(views.export_stats_pdf, auth, query=request.GET.dict(), method='GET')


# ══════════════════════════════════════════════════════════════
#  ملاحظات الطلاب (تاريخ الإضافة ثابت، وآخر محرر مستقل عن المنشئ)
# ══════════════════════════════════════════════════════════════

_NOTE_TEXT_SCHEMA = {'type': 'object', 'required': ['text'], 'properties': {
    'text': {'type': 'string', 'maxLength': 4000, 'description': 'نص الملاحظة غير فارغ'}}}


def _note_for(user, note_id):
    if note_id > 9223372036854775807:
        return None
    return student_notes.visible_notes(user).filter(pk=note_id).first()


@route('GET', 'student-notes/', 'student_notes.read', 'ملاحظات الطلاب من الأحدث إضافةً',
       params=[{'name': 'page', 'in': 'query', 'description': 'رقم الصفحة؛ 25 ملاحظة في الصفحة'},
               {'name': 'student_id', 'in': 'query', 'description': 'تصفية اختيارية حسب الطالب'}],
       tag='ملاحظات الطلاب', doc='الأستاذ يرى طلاب حلقاته فقط؛ ترتيب الملاحظات بتاريخ الإضافة لا آخر تعديل.')
def student_notes_list(request, auth):
    queryset = student_notes.visible_notes(auth.user)
    raw = request.GET.get('student_id')
    if raw:
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 18:
            return _err('معرّف الطالب غير صالح.')
        queryset = queryset.filter(student_id=int(raw))
    page = Paginator(queryset, 25).get_page(request.GET.get('page'))
    return _ok(notes=[student_notes.serialize(auth.user, note) for note in page],
               page=page.number, pages=page.paginator.num_pages, total=page.paginator.count)


@route('POST', 'student-notes/add/', 'student_notes.write', 'إضافة ملاحظة لطالب',
       body={'type': 'object', 'required': ['student_id', 'text'], 'properties': {
           'student_id': {'type': 'integer', 'minimum': 1},
           'text': {'type': 'string', 'maxLength': 4000}}}, tag='ملاحظات الطلاب')
def student_notes_add(request, auth):
    data = _body(request)
    raw = str(data.get('student_id') or '')
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 18:
        return _err('معرّف الطالب غير صالح.')
    student = student_notes.accessible_students(auth.user).filter(pk=int(raw)).first()
    if student is None:
        return _err('الطالب غير موجود أو خارج نطاقك.', status=404)
    try:
        note = student_notes.create_note(auth.user, student, data.get('text'))
    except ValidationError as exc:
        return _err(' '.join(exc.messages))
    return _ok(note=student_notes.serialize(auth.user, note))


@route('POST', 'student-notes/<int:note_id>/update/', 'student_notes.write', 'تعديل ملاحظة',
       body=_NOTE_TEXT_SCHEMA, tag='ملاحظات الطلاب',
       doc='الإدارة تعدّل الكل؛ الأستاذ يعدّل ما أنشأه فقط ضمن نطاقه. تاريخ الإضافة لا يتغير.')
def student_notes_update(request, auth, note_id):
    note = _note_for(auth.user, note_id)
    if note is None:
        return _err('الملاحظة غير موجودة أو خارج نطاقك.', status=404)
    if not student_notes.can_edit(auth.user, note):
        return _err('لا تستطيع تعديل هذه الملاحظة.', status=403)
    try:
        student_notes.update_note(auth.user, note, _body(request).get('text'))
    except ValidationError as exc:
        return _err(' '.join(exc.messages))
    return _ok(note=student_notes.serialize(auth.user, note))


@route('POST', 'student-notes/<int:note_id>/delete/', 'student_notes.write', 'حذف ملاحظة',
       tag='ملاحظات الطلاب', doc='الإدارة تحذف الكل؛ الأستاذ يحذف ما أنشأه فقط ضمن نطاقه.')
def student_notes_delete(request, auth, note_id):
    note = _note_for(auth.user, note_id)
    if note is None:
        return _err('الملاحظة غير موجودة أو خارج نطاقك.', status=404)
    if not student_notes.can_edit(auth.user, note):
        return _err('لا تستطيع حذف هذه الملاحظة.', status=403)
    note.delete()
    return _ok()


# ══════════════════════════════════════════════════════════════
#  الموجّه
# ══════════════════════════════════════════════════════════════

def _regex_name(pattern):
    return re.sub(r'<(?:\w+:)?(\w+)>', r'{\1}', pattern)


urlpatterns = [path(r['path'], r['view'], name='app_' + r['name']) for r in ROUTES]


def openapi_paths():
    """مسارات OpenAPI المولَّدة من الجدول نفسه (يستهلكها `api_docs`)."""
    out = {}
    for r in ROUTES:
        full = '/api/app/' + API_VERSION + '/' + _regex_name(r['path'])
        path_params = [{'name': n, 'in': 'path', 'required': True, 'schema': {'type': 'integer', 'minimum': 1}}
                       for n in re.findall(r'<(?:\w+:)?(\w+)>', r['path'])]
        query = [{'name': p['name'], 'in': p.get('in', 'query'), 'required': bool(p.get('required')),
                  'description': p.get('description', ''), 'schema': {'type': 'string'}} for p in r['params']]
        roles_ok = [P.ROLE_LABELS[k] for k in (P.ROLE_DEVELOPER, P.ROLE_ADMIN, P.ROLE_TEACHER,
                                               P.ROLE_TEACHER_SABR, P.ROLE_VIEWER)
                    if (r['cap'] is None or r['cap'] in P.capabilities_of_role(k))]
        desc = r['doc'] + ('\n\n' if r['doc'] else '')
        desc += ('القدرة المطلوبة: `%s` — %s.\n' % (r['cap'], P.CAPABILITIES[r['cap']]) if r['cap'] else 'متاحة لكل حساب صالح.\n')
        desc += 'الأدوار: ' + '، '.join(roles_ok) + '.'
        op = {'summary': r['summary'], 'tags': [r['tag']], 'description': desc,
              'responses': {'200': {'description': 'نجح الطلب', 'content': {'application/json': {'schema': {'type': 'object'}}}},
                            '400': {'description': 'بيانات غير صالحة'},
                            '401': {'description': 'المصادقة مطلوبة أو انتهت صلاحيتها'},
                            '403': {'description': 'الدور لا يملك هذه القدرة أو خارج نطاقه'}},
              'security': [] if r['public'] else [{'bearerAuth': []}]}
        if path_params or query:
            op['parameters'] = path_params + query
        if r['body'] is not None:
            op['requestBody'] = {'required': True, 'content': {r.get('content', 'application/json'): {'schema': r['body']}}}
        out.setdefault(full, {})[r['method'].lower()] = op
    return out
