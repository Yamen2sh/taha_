"""
واجهة تطبيق الأساتذة (Flutter) — عقد JSON مطابق حرفياً لما يستهلكه التطبيق.

هذه **طبقة توافق** مستقلّة عن `halaqat/api` (واجهة REST العامة): المسارات هنا تحت
`/api/teacher-app/` وتُعيد الشكل الذي يقرأه التطبيق (`{ok: true, ...}`)، مع توكن
Bearer بلا جلسات متصفح ولا CSRF.

نموذج الأمان:
  • الدخول بحساب Django عادي (اسم مستخدم + كلمة مرور مخزَّنة مجزَّأة في قاعدة الموقع)،
    ولا يُقبل إلا حساب مرتبط بأستاذ عبر `TeacherAccount`.
  • التوكن: `itsdangerous`-style HMAC موقّع بـ SECRET_KEY يحمل `user_id` وتاريخ الإصدار
    ومدة صلاحية — لا يُخزَّن في القاعدة، ويُلغى تلقائياً بانقضاء مدته أو تغيير SECRET_KEY.
  • كل نقطة تتحقق من التوكن وتحصُر العمل في حلقات ذلك الأستاذ فقط.

الأرقام كلها من نفس نواة الموقع (`views._attendance_history`, `Recitation.range_display`,
`views._parse_recitation_post`) فلا تختلف عن الصفحات.
"""
import base64
import binascii
import datetime
import hashlib
import hmac
import json
import logging
import time

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import cache_utils, throttle, views
from .models import (Attendance, Circle, Recitation, Student, Teacher,
                     TeacherAttendance)
from .quran import LAST_PAGE, page_of

log = logging.getLogger(__name__)

TOKEN_TTL_DAYS = 30
_TOKEN_VERSION = 'v1'
# أقصى مدة يُقبل فيها التوكن من المستقبل (ساعة تسامح لاختلاف الساعات)
_CLOCK_SKEW = 3600


# ══════════════════════════════════════════════════════════════
#  CORS + preflight (نسخة الويب من التطبيق تعمل من أصل/منفذ آخر)
# ══════════════════════════════════════════════════════════════

def _cors(response):
    """رؤوس CORS للسماح بنسخة الويب (Flutter web) على نطاق آخر."""
    origin = _current_origin()
    response['Access-Control-Allow-Origin'] = origin or '*'
    response['Access-Control-Allow-Headers'] = 'Authorization, Content-Type, Accept'
    response['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    response['Access-Control-Max-Age'] = '86400'
    response['Access-Control-Expose-Headers'] = 'Content-Disposition'    # اسم الملف عند تنزيل CSV/PDF من نسخة الويب
    if origin:
        response['Vary'] = 'Origin'
    return response


_ORIGIN = {'value': ''}


def _current_origin():
    return _ORIGIN['value']


def app_endpoint(view):
    """
    مُزيِّن موحَّد لنقاط التطبيق:
      • يمرّر OPTIONS (preflight) بلا مصادقة، فالمتصفح لا يرسل التوكن فيه.
      • يُضيف رؤوس CORS لكل استجابة، خطأً كانت أو نجاحاً.
      • يمنع الكاش: البيانات متغيّرة، وردّ قديم يظهر كأنه «لم يُحفظ».
    """
    def wrapper(request, *args, **kwargs):
        _ORIGIN['value'] = request.META.get('HTTP_ORIGIN', '')
        if request.method == 'OPTIONS':
            from django.http import HttpResponse
            return _cors(HttpResponse(status=204))
        response = view(request, *args, **kwargs)
        response['Cache-Control'] = 'no-store'
        return _cors(response)
    wrapper.__name__ = getattr(view, '__name__', 'endpoint')
    wrapper.__doc__ = getattr(view, '__doc__', None)
    wrapper.__wrapped__ = view            # تستعمله واجهة التطبيق الموحَّدة للوصول إلى المنطق بلا مصادقة الأستاذ
    return wrapper


# ══════════════════════════════════════════════════════════════
#  أدوات الاستجابة
# ══════════════════════════════════════════════════════════════

def _ok(**payload):
    body = {'ok': True}
    body.update(payload)
    return JsonResponse(body)


def _err(message, status=400):
    return JsonResponse({'ok': False, 'error': message}, status=status)


def _body(request):
    """يقرأ جسم JSON أو نموذج POST، ويُعيد قاموساً (فارغاً عند الفشل)."""
    raw = request.body or b''
    if raw:
        try:
            data = json.loads(raw.decode('utf-8'))
            if isinstance(data, dict):
                return data
        except (ValueError, UnicodeDecodeError):
            pass
    return request.POST.dict()


def _int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError, AttributeError):
        return default


def _date(value, default=None):
    """يقبل YYYY-MM-DD فقط — نفس صيغة التطبيق."""
    if not value:
        return default
    try:
        return datetime.datetime.strptime(str(value).strip(), '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return default


# ══════════════════════════════════════════════════════════════
#  التوكن (HMAC موقّع — بلا جدول ولا جلسات)
# ══════════════════════════════════════════════════════════════

def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _unb64(text):
    pad = '=' * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _secret(user_id):
    """مفتاح التوقيع يشمل كلمة المرور المجزّأة: تغييرها يُسقط كل الرموز السابقة."""
    from django.contrib.auth import get_user_model
    password = get_user_model().objects.filter(pk=user_id).values_list('password', flat=True).first() or ''
    return (str(getattr(settings, 'SECRET_KEY', '') or '') + password).encode('utf-8')


def make_token(user_id):
    """توكن = base64(payload).base64(hmac). يحمل user_id ووقت الإصدار."""
    payload = json.dumps({
        'v': _TOKEN_VERSION,
        'uid': int(user_id),
        'iat': int(time.time()),
    }, separators=(',', ':'), sort_keys=True).encode('utf-8')
    body = _b64(payload)
    sig = hmac.new(_secret(int(user_id)), body.encode('ascii'), hashlib.sha256).digest()
    return f'{body}.{_b64(sig)}'


def read_token(token):
    """يتحقق من التوكن ويعيد user_id أو None. لا يرفع استثناءات أبداً."""
    if not token or '.' not in token:
        return None
    body, _, sig = token.partition('.')
    try:
        data = json.loads(_unb64(body).decode('utf-8'))
        claimed = _int(data.get('uid'))
        if not claimed:
            return None
        expected = hmac.new(_secret(claimed), body.encode('ascii'), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(sig)):
            return None
    except (ValueError, UnicodeDecodeError, binascii.Error, TypeError, AttributeError, OverflowError):
        return None
    if data.get('v') != _TOKEN_VERSION:
        return None
    issued = _int(data.get('iat'))
    uid = _int(data.get('uid'))
    if not issued or not uid:
        return None
    age = time.time() - issued
    if age < -_CLOCK_SKEW or age > TOKEN_TTL_DAYS * 86400:
        return None
    return uid


def _bearer(request):
    header = request.META.get('HTTP_AUTHORIZATION') or ''
    parts = header.split(None, 1)
    if len(parts) == 2 and parts[0].lower() in ('bearer', 'token'):
        return parts[1].strip()
    return None


class _AppAuth:
    """
    نتيجة المصادقة: المستخدم + الأستاذ + حلقاته.

    `circles` مرتَّبة: الحلقة الأساسية (teacher) أولاً ثم البديلة ثم المرتبطة —
    والتطبيق يفترض حلقة واحدة، فنأخذ الأولى كـ «حلقة التطبيق».
    """

    def __init__(self, user, teacher, circles):
        self.user = user
        self.teacher = teacher
        self.circles = circles

    @property
    def circle(self):
        return self.circles[0] if self.circles else None

    def can_use(self, circle_id):
        return any(c.id == circle_id for c in self.circles)


def authenticate(request):
    """
    يعيد `_AppAuth` أو JsonResponse خطأ (401).
    يُقبل أيضاً حساب superuser بلا أستاذ — يرى كل الحلقات (للاختبار من التطبيق).
    """
    uid = read_token(_bearer(request))
    if not uid:
        return _err('انتهت الجلسة، أعد الدخول.', status=401)
    from django.contrib.auth import get_user_model
    user = get_user_model().objects.filter(pk=uid, is_active=True).first()
    if user is None:
        return _err('انتهت الجلسة، أعد الدخول.', status=401)

    teacher = getattr(user, 'teacher_account', None)
    teacher = teacher.teacher if teacher else None

    if user.is_superuser:
        circles = list(Circle.objects.order_by('display_order', 'name', 'id'))
    elif teacher is not None:
        primary = list(Circle.objects.filter(teacher=teacher))
        substitute = list(Circle.objects.filter(substitute_teacher=teacher,
                                                substitute_date=timezone.localdate()).exclude(
            id__in=[c.id for c in primary]))
        circles = primary + substitute
    else:
        # حساب بلا أستاذ ولا إدارة: لا يملك أي حلقة ⇒ لا يُسمح له بشيء.
        return _err('هذا الحساب غير مرتبط بأستاذ — راجع الإدارة.', status=403)

    if not circles:
        return _err('لا توجد حلقة مسنَدة لهذا الحساب.', status=403)
    return _AppAuth(user, teacher, circles)


def _auth_required(view):
    """مُزيِّن: يمنع الوصول بلا توكن صالح ويمرّر `auth` كوسيط أول."""
    def wrapper(request, *args, **kwargs):
        auth = authenticate(request)
        if isinstance(auth, JsonResponse):
            return auth
        wanted = request.GET.get('circle_id')
        if wanted is None and request.method == 'POST':
            wanted = _body(request).get('circle_id')
        if wanted not in (None, ''):
            wanted = _int(wanted)
            if wanted is None or not auth.can_use(wanted):
                return _err('هذه الحلقة ليست من حلقاتك.', status=403)
            auth.circles.sort(key=lambda c: c.id != wanted)      # المطلوبة أولاً ⇒ auth.circle
        return view(request, auth, *args, **kwargs)
    wrapper.__name__ = getattr(view, '__name__', 'wrapped')
    wrapper.__doc__ = getattr(view, '__doc__', None)
    wrapper.__wrapped__ = view
    return wrapper


# ══════════════════════════════════════════════════════════════
#  أشكال البيانات التي يقرأها التطبيق (models.dart)
# ══════════════════════════════════════════════════════════════

def _circle_info(circle):
    """CircleInfo: id · name · teacher_name · student_count"""
    return {
        'id': circle.id,
        'name': circle.name,
        'teacher_name': circle.teacher.name if circle.teacher_id else '',
        'student_count': circle.current_student_count(),
    }


def _history(circle, student_ids, before_date, model=Attendance):
    """
    HistoryCell[]: [{date, status}] — الأيام المسجَّلة في آخر ٤ أسابيع قبل `before_date`.
    نُعيد قائمة مسطَّحة (لا مجمَّعة بالأسابيع) لأن التطبيق يقرأ `history.cells`.
    """
    if not student_ids:
        return {}
    data = views._attendance_history(model, {'student__circle': circle}, student_ids, before_date)
    out = {}
    for sid, payload in data.items():
        cells = []
        for week in payload.get('weeks') or []:
            for cell in week.get('cells') or []:
                if cell.get('date'):
                    cells.append({'date': cell['date'].isoformat(), 'status': cell.get('status')})
        cells.sort(key=lambda c: c['date'])
        out[sid] = {'cells': cells, 'rate': payload.get('rate')}
    return out


def _last_pages(student_ids):
    """آخر صفحة مسمّعة لكل طالب (من حقل to_page، وإلا من نهاية النطاق)."""
    out = {}
    rows = (Recitation.objects
            .filter(student_id__in=student_ids, kind='new').exclude(partner_role='listener')
            .order_by('student_id', '-date', '-id')
            .values('student_id', 'to_page', 'to_surah', 'to_ayah'))
    for row in rows:
        sid = row['student_id']
        if sid in out:
            continue
        page = row['to_page']
        if not page:
            try:
                page = page_of(row['to_surah'], row['to_ayah'])
            except Exception:
                page = None
        out[sid] = page
    return out


def _recitation_json(rec, today=None):
    """RecitationEntry: id · student_id · date · kind · mode · from_page · to_page ·
    surah · surah_name · range_display · grade · notes · ayah_count"""
    today = today or timezone.localdate()
    return {
        'id': rec.id,
        'student_id': rec.student_id,
        'date': rec.date.isoformat(),
        'kind': rec.kind,
        'mode': rec.mode or 'pages',
        'from_page': rec.from_page,
        'to_page': rec.to_page,
        'fraction': rec.fraction,
        'surah': rec.surah,
        'surah_name': rec.surah_name,
        'range_display': rec.range_display,
        'grade': rec.grade or None,
        'notes': rec.notes_display,
        'ayah_count': rec.ayah_count,
        'partner_id': rec.partner_id,
        'partner_name': rec.partner_name,
        'partner_role': rec.partner_role,
        'naqarat': rec.naqarat,
        'raddat': rec.raddat,
    }


# ══════════════════════════════════════════════════════════════
#  POST /api/teacher-app/login/
# ══════════════════════════════════════════════════════════════

@csrf_exempt
@app_endpoint
@require_POST
def login(request):
    """دخول باسم المستخدم وكلمة المرور ⇒ توكن Bearer + بيانات الحلقة."""
    from django.contrib.auth import authenticate as django_authenticate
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
        # رسالة واحدة للحالتين: لا نكشف وجود الحساب
        return _err('اسم المستخدم أو كلمة المرور غير صحيحة.', status=401)

    throttle.succeeded(request, username)
    teacher = getattr(user, 'teacher_account', None)
    teacher = teacher.teacher if teacher else None
    if user.is_superuser:
        circles = list(Circle.objects.order_by('display_order', 'name', 'id'))
    elif teacher is not None:
        primary = list(Circle.objects.filter(teacher=teacher))
        circles = primary + list(Circle.objects.filter(
            substitute_teacher=teacher, substitute_date=timezone.localdate()
        ).exclude(id__in=[c.id for c in primary]))
    else:
        return _err('هذا الحساب غير مرتبط بأستاذ — راجع الإدارة.', status=403)
    if not circles:
        return _err('لا توجد حلقة مسنَدة لهذا الحساب.', status=403)

    return _ok(token=make_token(user.id), circle=_circle_info(circles[0]),
               circles=[_circle_info(c) for c in circles])


# ══════════════════════════════════════════════════════════════
#  GET /api/teacher-app/ping/
# ══════════════════════════════════════════════════════════════

@csrf_exempt
@app_endpoint
@require_GET
def ping(request):
    """اختبار اتصال عام بلا تسجيل دخول أو بيانات خاصة؛ لا يفحص صلاحية التوكن."""
    return _ok(server='taha', version=_TOKEN_VERSION,
               today=timezone.localdate().isoformat())


# ══════════════════════════════════════════════════════════════
#  GET /api/teacher-app/circle/students/?date=
# ══════════════════════════════════════════════════════════════

@csrf_exempt
@app_endpoint
@require_GET
@_auth_required
def circle_students(request, auth):
    """
    الطلاب + حالة اليوم + آخر أسابيع + آخر صفحة، وحالة حضور الأستاذ.

    `?date=` اختياري (افتراضي اليوم). لا يُقبل تاريخ مستقبلي.
    """
    circle = auth.circle
    today = timezone.localdate()
    raw_date = request.GET.get('date')
    day = _date(raw_date)                     # بلا افتراضي: نميّز «تالف» من «غير مُرسَل»
    if raw_date and day is None:
        return _err('صيغة التاريخ غير صحيحة (YYYY-MM-DD).')
    day = day or today
    if day > today:
        day = today

    students = list(circle.current_students().prefetch_related('extra_phones').order_by('name', 'id'))
    ids = [s.id for s in students]

    statuses = dict(Attendance.objects
                    .filter(student_id__in=ids, date=day)
                    .values_list('student_id', 'status'))
    histories = _history(circle, ids, day)
    last_pages = _last_pages(ids)

    teacher_rec = None
    if circle.teacher_id:
        rec = (TeacherAttendance.objects
               .filter(teacher=circle.teacher, date=day)
               .order_by('-id').first())
        teacher_rec = rec

    payload = {
        'date': day.isoformat(),
        'circle': _circle_info(circle),
        'teacher': ({
            'id': circle.teacher.id,
            'name': circle.teacher.name,
            'status': teacher_rec.status if teacher_rec else None,
        } if circle.teacher_id else None),
        'students': [{
            'id': s.id,
            'name': s.name,
            'notes': s.notes,
            # الأرقام بصفاتها: [{'order','label','number','key'}] جاهزة للعرض والمراسلة
            'phones': s.phone_entries(),
            'status': statuses.get(s.id),
            'history': histories.get(s.id) or {'cells': [], 'rate': None},
            'historyRate': (histories.get(s.id) or {}).get('rate'),
            'last_page': last_pages.get(s.id),
        } for s in students],
    }
    # التطبيق يقرأ `history.cells` و `history.rate` (لا historyRate) — نُبقي الاثنين
    # لتفادي أي التباس في الإصدارات القديمة من التطبيق.
    for row in payload['students']:
        row['history_rate'] = row.pop('historyRate')
    return _ok(**payload)


# ══════════════════════════════════════════════════════════════
#  POST /api/teacher-app/circle/attendance/
# ══════════════════════════════════════════════════════════════

@csrf_exempt
@app_endpoint
@require_POST
@_auth_required
def circle_attendance(request, auth):
    """
    حفظ الحضور — دفعة أو فرد، أو حضور الأستاذ.

    صورتان:
      {'date': 'YYYY-MM-DD', 'records': [{'student_id': 1, 'status': 'present'}, ...]}
      {'date': 'YYYY-MM-DD', 'kind': 'teacher', 'status': 'present'}
    """
    circle = auth.circle
    data = _body(request)
    today = timezone.localdate()
    raw_date = data.get('date')
    if not raw_date:
        return _err('أرسل التاريخ بصيغة YYYY-MM-DD.')
    day = _date(raw_date)
    if day is None:
        return _err('صيغة التاريخ غير صحيحة (YYYY-MM-DD).')
    if day > today:
        return _err('لا يمكن تسجيل حضور لتاريخ مستقبلي.')

    valid_status = dict(Attendance.STATUS_CHOICES)

    # ── حضور الأستاذ ──
    if str(data.get('kind') or '') == 'teacher':
        status = str(data.get('status') or '')
        if status not in valid_status:
            return _err('الحالة غير صالحة.')
        if not circle.teacher_id:
            return _err('لا يوجد أستاذ مسؤول عن هذه الحلقة.')
        record, _ = TeacherAttendance.objects.update_or_create(
            teacher=circle.teacher, circle=circle, date=day,
            defaults={'status': status})
        cache_utils.invalidate_stats()
        return _ok(saved=[], teacher={'id': circle.teacher_id, 'status': record.status},
                   date=day.isoformat())

    # ── حضور الطلاب ──
    records = data.get('records')
    if not isinstance(records, list) or not records:
        # دعم صورة الحفظ الفردي أيضاً
        if data.get('student_id') is not None:
            records = [{'student_id': data.get('student_id'), 'status': data.get('status')}]
        else:
            return _err('أرسل records أو student_id.')

    allowed = set(circle.current_students().values_list('id', flat=True))
    cleaned, rejected = [], []
    for item in records:
        if not isinstance(item, dict):
            rejected.append({'student_id': None, 'reason': 'صيغة غير صالحة'})
            continue
        sid = _int(item.get('student_id'))
        st = str(item.get('status') or '')
        if sid is None or st not in valid_status:
            rejected.append({'student_id': sid, 'reason': 'بيانات غير صالحة'})
        elif sid not in allowed:
            # المفصول/المنتظر/الموقوف/طالب حلقة أخرى: لا يُسجَّل له شيء
            rejected.append({'student_id': sid, 'reason': 'ليس من طلاب هذه الحلقة حالياً'})
        else:
            cleaned.append((sid, st))

    if not cleaned and rejected:
        return _err('لم تُحفظ أي حالة: ' + rejected[0]['reason'])

    with transaction.atomic():
        for sid, st in cleaned:
            Attendance.objects.update_or_create(
                student_id=sid, date=day, defaults={'status': st})
    cache_utils.invalidate_stats()

    return _ok(date=day.isoformat(), saved=[sid for sid, _ in cleaned],
               rejected=rejected)


# ══════════════════════════════════════════════════════════════
#  GET /api/teacher-app/circle/stats/?from=&to=
# ══════════════════════════════════════════════════════════════

def _pct(part, whole):
    return round(part / whole * 100) if whole else None


def _week_start(day):
    """بداية الأسبوع (السبت) — نفس اصطلاح الموقع في `_attendance_history`."""
    return day - datetime.timedelta(days=(day.weekday() + 2) % 7)


@csrf_exempt
@app_endpoint
@require_GET
@_auth_required
def circle_stats(request, auth):
    """
    ملخص الفترة + جدول الطلاب + اتجاه أسبوعي/شهري.

    كل الأرقام على **الطلاب الموجودين فعلاً** في الحلقة (لا مفصول ولا منتظر ولا موقوف)،
    ومن سجلات الحضور الخاصة بهم أينما سُجِّلت.
    """
    circle = auth.circle
    today = timezone.localdate()

    date_from = _date(request.GET.get('from'))
    date_to = _date(request.GET.get('to'))
    if request.GET.get('from') and not date_from:
        return _err('صيغة «from» غير صحيحة (YYYY-MM-DD).')
    if request.GET.get('to') and not date_to:
        return _err('صيغة «to» غير صحيحة (YYYY-MM-DD).')
    if not date_from or not date_to:
        return _err('أرسل from و to بصيغة YYYY-MM-DD.')
    if date_from > date_to:
        return _err('تاريخ البداية بعد تاريخ النهاية.')
    date_to = min(date_to, today)

    students = list(circle.current_students().order_by('name', 'id'))
    ids = [s.id for s in students]

    records = list(Attendance.objects
                   .filter(student_id__in=ids, date__gte=date_from, date__lte=date_to)
                   .values_list('student_id', 'date', 'status'))

    # أيام الدوام الفعلية = أي يوم سُجّل فيه حضور لأحد طلاب الحلقة الحاليين
    session_days = sorted({d for _, d, _ in records})

    per_student = {sid: {'present': 0, 'late': 0, 'excused': 0, 'absent': 0} for sid in ids}
    for sid, _, st in records:
        if st in per_student.get(sid, {}):
            per_student[sid][st] += 1

    totals = {'present': 0, 'late': 0, 'excused': 0, 'absent': 0}
    for counts in per_student.values():
        for key in totals:
            totals[key] += counts[key]

    counted = totals['present'] + totals['late'] + totals['absent']
    summary = {
        'present': totals['present'],
        'late': totals['late'],
        'absent': totals['absent'],
        'excused': totals['excused'],
        'sessions': len(session_days),
        'unrecorded': max(len(session_days) * len(ids)
                          - sum(totals.values()), 0),
        'rate': _pct(totals['present'] + totals['late'], counted),
    }

    # التسميع داخل الفترة: عدد السجلات وعدد الآيات (قراءة على الحاضر لا تُحتسب حفظاً)
    rec_rows = (Recitation.objects
                .filter(student_id__in=ids, date__gte=date_from, date__lte=date_to)
                .exclude(kind='reading').exclude(partner_role='listener'))
    rec_count, rec_ayahs = {}, {}
    for rec in rec_rows:
        rec_count[rec.student_id] = rec_count.get(rec.student_id, 0) + 1
        rec_ayahs[rec.student_id] = rec_ayahs.get(rec.student_id, 0) + (rec.ayah_count or 0)

    last_pages = _last_pages(ids)

    rows = []
    for s in students:
        counts = per_student.get(s.id, {})
        own_counted = counts.get('present', 0) + counts.get('late', 0) + counts.get('absent', 0)
        rows.append({
            'id': s.id,
            'name': s.name,
            'present': counts.get('present', 0),
            'late': counts.get('late', 0),
            'absent': counts.get('absent', 0),
            'excused': counts.get('excused', 0),
            'sessions': len(session_days),
            'rate': _pct(counts.get('present', 0) + counts.get('late', 0), own_counted),
            'recitations': rec_count.get(s.id, 0),
            'ayahs': rec_ayahs.get(s.id, 0),
            'last_page': last_pages.get(s.id),
        })
    rows.sort(key=lambda r: (-(r['rate'] if r['rate'] is not None else -1), r['name']))

    # الاتجاه الأسبوعي: ٨ أسابيع تنتهي بهذا الأسبوع (نسبة الحضور لكل أسبوع)
    weekly = []
    this_week = _week_start(min(date_to, today))
    for back in range(7, -1, -1):
        start = this_week - datetime.timedelta(days=7 * back)
        end = min(start + datetime.timedelta(days=6), today)
        if start > today:
            continue
        week_recs = [st for _, d, st in records if start <= d <= end]
        present = sum(1 for st in week_recs if st in ('present', 'late'))
        counted_week = sum(1 for st in week_recs if st in ('present', 'late', 'absent'))
        weekly.append({'start': start.isoformat(), 'rate': _pct(present, counted_week)})

    # الاتجاه الشهري: آخر ٤ أشهر حتى تاريخ النهاية
    monthly = []
    anchor = date_to.replace(day=1)
    for back in range(3, -1, -1):
        index = anchor.year * 12 + anchor.month - 1 - back
        month = datetime.date(index // 12, index % 12 + 1, 1)
        nxt = (month + datetime.timedelta(days=32)).replace(day=1)
        span = [st for _, d, st in records if month <= d < nxt]
        present = sum(1 for st in span if st in ('present', 'late'))
        counted_month = sum(1 for st in span if st in ('present', 'late', 'absent'))
        monthly.append({'month': month.strftime('%Y-%m'), 'rate': _pct(present, counted_month)})

    return _ok(**{'from': date_from.isoformat(), 'to': date_to.isoformat()},
               circle=_circle_info(circle), summary=summary,
               students=rows, weekly=weekly, monthly=monthly)


# ══════════════════════════════════════════════════════════════
#  التسميع
# ══════════════════════════════════════════════════════════════

def _student_in_scope(auth, student_id):
    """الطالب يجب أن يكون من طلاب حلقات الأستاذ (لا حلقة أجنبية)."""
    student = Student.objects.select_related('circle').filter(pk=student_id).first()
    if student is None:
        return None, _err('الطالب غير موجود.', status=404)
    if student.circle_id is None or not auth.can_use(student.circle_id):
        return None, _err('هذا الطالب ليس في حلقاتك.', status=403)
    return student, None


class _FormShim(HttpRequest):
    """يحوّل قاموس JSON إلى `request.POST` حتى تعمل `views._parse_recitation_post`."""

    def __init__(self, data):
        super().__init__()
        self.method = 'POST'
        self._data = {k: ('' if v is None else str(v)) for k, v in data.items()}
        self.POST = _QueryLike(self._data)


class _QueryLike(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)


def _recitation_request(data):
    return _FormShim(data)


@csrf_exempt
@app_endpoint
@require_POST
@_auth_required
def recitation_add(request, auth):
    """إضافة تسميع — بنفس قواعد الموقع (نطاق الصفحات، الحفظ الجديد، وضع السور)."""
    data = _body(request)
    student_id = _int(data.get('student_id'))
    if student_id is None:
        return _err('أرسل student_id.')
    student, error = _student_in_scope(auth, student_id)
    if error:
        return error

    # منع التكرار **قبل** أي تحقق: العملية المؤجَّلة تُرسَل مرة أخرى، وقواعد «الحفظ
    # الجديد» سترفضها الآن لأن السجل الأصلي صار «آخر صفحة مسمّعة» — فيجب أن نُعيد
    # السجل نفسه بدل خطأ. (نفس سلوك الموقع في recitation_add)
    uid = str(data.get('client_uid') or '').strip()[:60]
    if uid:
        existing = student.recitations.filter(notes__startswith='[uid:' + uid + ']').first()
        if existing is not None:
            return _ok(recitation=_recitation_json(existing), duplicate=True)

    parsed, message = views._parse_recitation_post(_recitation_request(data), student=student)
    if message:
        return _err(message)

    if uid:
        parsed['notes'] = ('[uid:' + uid + '] ' + parsed.get('notes', ''))[:255]

    # `_parse_recitation_post` يُعيد الشريك ككائن تحت مفتاح partner — يجب تمريره
    # للسجل نفسه (partner + partner_name) وإلا فُقد السرد من جهة السارد.
    partner = parsed.pop('partner', None)
    parsed['partner_role'] = 'reciter' if partner else ''
    if partner is not None:
        parsed['partner_name'] = partner.name[:150]
    with transaction.atomic():
        rec = Recitation.objects.create(student=student, partner=partner, **parsed)
        if partner is not None:
            twin = Recitation.objects.create(
                student=partner,
                date=parsed['date'], kind=parsed['kind'], grade=parsed.get('grade', ''),
                mode=parsed['mode'], from_page=parsed['from_page'], to_page=parsed['to_page'],
                surah=parsed.get('surah'),
                from_surah=parsed['from_surah'], from_ayah=parsed['from_ayah'],
                to_surah=parsed['to_surah'], to_ayah=parsed['to_ayah'], fraction=parsed.get('fraction'),
                partner=student, partner_name=student.name[:150],
                partner_role='listener', notes=f'سرد مع {student.name}'[:255],
            )
            rec.pair_sibling_id, twin.pair_sibling_id = twin.pk, rec.pk
            rec.save(update_fields=['pair_sibling'])
            twin.save(update_fields=['pair_sibling'])
    cache_utils.invalidate_stats()
    return _ok(recitation=_recitation_json(rec))


@csrf_exempt
@app_endpoint
@require_POST
@_auth_required
def recitation_update(request, auth):
    """تعديل تسميع — ويُحدَّث شقّ السرد الآخر معه كما في الموقع."""
    data = _body(request)
    rec_id = _int(data.get('id'))
    if rec_id is None:
        return _err('أرسل id.')
    rec = (Recitation.objects.select_related('student')
           .filter(pk=rec_id).first())
    if rec is None:
        return _err('سجل التسميع غير موجود.', status=404)
    if not auth.can_use(rec.student.circle_id) if rec.student.circle_id else True:
        return _err('هذا السجل ليس في حلقاتك.', status=403)

    parsed, message = views._parse_recitation_post(_recitation_request(data), existing=rec)
    if message:
        return _err(message)

    if parsed['partner'] is not None and parsed['partner'].id == rec.student_id:
        return _err('لا يمكن أن يسرد الطالب مع نفسه')
    partner = parsed['partner']
    if partner is not None and not auth.can_use(partner.circle_id):
        return _err('الطالب المشارك ليس في حلقاتك.', status=403)
    views._apply_recitation_update(rec, parsed, partner_sent='partner_id' in data)
    cache_utils.invalidate_stats()
    return _ok(recitation=_recitation_json(rec))


@csrf_exempt
@app_endpoint
@require_POST
@_auth_required
def recitation_delete(request, auth):
    """حذف تسميع — وحذف شقّي السرد معاً كما في الموقع."""
    data = _body(request)
    rec_id = _int(data.get('id'))
    if rec_id is None:
        return _err('أرسل id.')
    rec = Recitation.objects.select_related('student').filter(pk=rec_id).first()
    if rec is None:
        return _err('سجل التسميع غير موجود.', status=404)
    if not rec.student.circle_id or not auth.can_use(rec.student.circle_id):
        return _err('هذا السجل ليس في حلقاتك.', status=403)

    # نحذف الشقّين معاً. لا نُصفّر `pair_sibling` قبل الحذف: الحذف بـ on_delete=SET_NULL
    # يتكفّل بالرابط، وتصفيره أولاً يفقدنا الشقّ الآخر فلا يُحذف.
    twin = views._twin_of(rec)
    twin_id = twin.pk if twin else None
    with transaction.atomic():
        rec.delete()
        if twin_id:
            Recitation.objects.filter(pk=twin_id).delete()
    cache_utils.invalidate_stats()
    return _ok(deleted=rec_id)


@csrf_exempt
@app_endpoint
@require_GET
@_auth_required
def student_recitations(request, auth):
    """سجل تسميع الطالب + آخر صفحة وصلها (لزر «تكملة من آخر صفحة»)."""
    student_id = _int(request.GET.get('student_id'))
    if student_id is None:
        return _err('أرسل student_id.')
    student, error = _student_in_scope(auth, student_id)
    if error:
        return error

    limit = _int(request.GET.get('limit'), 30) or 30
    limit = max(1, min(limit, 200))
    rows = student.recitations.all()[:limit]
    today = timezone.localdate()

    return _ok(
        student={'id': student.id, 'name': student.name,
                 'circle': student.circle.name if student.circle_id else '',
                 'circle_id': student.circle_id},
        recitations=[_recitation_json(r, today) for r in rows],
        last_page=views._last_recited_page(student),
        last_page_max=LAST_PAGE,
        total=student.recitations.count(),
    )
