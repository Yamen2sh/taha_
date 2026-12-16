"""
خدمة إحصاءات الأستاذ للـ API: أرقام صافية بلا أي قوالب.

تُعيد استخدام نفس نواة الحساب في الموقع (`views._stats_context`) حتى تتطابق الأرقام
100% مع صفحة الإحصاءات — فلا مصدرَين للحقيقة.
"""
import datetime

from django.http import QueryDict
from django.utils import timezone

from .. import views
from ..models import Circle

ALLOWED_SORTS = ('absence', 'rate', 'present', 'late', 'excused', 'unrecorded',
                 'name', 'age', 'circle', 'sabr', 'diff')


class _Request:
    """بديل خفيف عن HttpRequest: نواة الحساب تقرأ GET و user فقط."""

    def __init__(self, params, user):
        self.GET = params
        self.user = user
        self.method = 'GET'


def resolve_scope(user, circle_id, allowed_ids):
    """
    يتحقق من نطاق الطلب: `circle_id` يجب أن يكون من حلقات المستخدم.
    يعيد (scope_value, circle_object|None) أو يرفع ValueError إن كان ممنوعاً.
    """
    if circle_id in (None, '', 'all'):
        if allowed_ids is None:
            return 'all', None
        # أستاذ بحلقة واحدة: النطاق الافتراضي هو حلقته (لا معنى لعرض «كامل المسجد»)
        if len(allowed_ids) == 1:
            cid = next(iter(allowed_ids))
            return str(cid), Circle.objects.filter(pk=cid).first()
        return 'all', None
    try:
        cid = int(circle_id)
    except (TypeError, ValueError):
        raise ValueError('معرّف الحلقة غير صالح')
    if allowed_ids is not None and cid not in allowed_ids:
        raise ValueError('لا تملك صلاحية على هذه الحلقة')
    circle = Circle.objects.filter(pk=cid).first()
    if circle is None:
        raise ValueError('الحلقة غير موجودة')
    return str(cid), circle


def build_params(circle_id, date_from=None, date_to=None, sort=None, sort_dir=None,
                 age_min=None, age_max=None, q=None, who='students', page=None):
    params = QueryDict(mutable=True)
    if circle_id not in (None, '', 'all'):
        params['scope'] = str(circle_id)
    if date_from:
        params['from'] = date_from if isinstance(date_from, str) else date_from.isoformat()
    if date_to:
        params['to'] = date_to if isinstance(date_to, str) else date_to.isoformat()
    if sort in ALLOWED_SORTS:
        params['sort'] = sort
    if sort_dir in ('asc', 'desc'):
        params['dir'] = sort_dir
    if age_min is not None:
        params['age_min'] = str(age_min)
    if age_max is not None:
        params['age_max'] = str(age_max)
    if q:
        params['q'] = q
    if who in ('students', 'staff', 'both'):
        params['who'] = who
    if page:
        params['page'] = str(page)
    return params


def _person(p):
    """نُظّف صف الطالب: نحذف الحقول الداخلية ونحوّل التواريخ إلى نص."""
    keep = ('id', 'name', 'sub', 'age', 'present', 'late', 'excused', 'absent',
            'expected', 'unrecorded', 'total', 'rate', 'pct_present', 'pct_late',
            'pct_excused', 'pct_absent', 'pct_unrecorded', 'diff', 'sabr',
            'rank', 'peer_avg', 'peer_n', 'months', 'mrate')
    return {k: p.get(k) for k in keep if k in p}


def build_stats(user, params, page_size=25):
    """
    يحسب الإحصاءات ويعيد قاموساً جاهزاً للـ API.

    يعيد: period · scope · summary · monthly · sources · chart · students · sabr
    """
    ctx = views._stats_context(_Request(params, user), paginate=True)

    students = ctx.get('students_stats')
    staff = ctx.get('staff_stats')
    sabr = ctx.get('sabr_stats')
    today = ctx.get('today') or timezone.localdate()

    def block(base):
        """يُعيد الشكل النهائي لفئة (طلاب/كادر) بأسماء حقول النواة الفعلية."""
        if base is None:
            return None
        return {
            'summary': {
                'counts': {k: base.get(k, 0) for k in ('present', 'late', 'excused', 'absent')},
                'percentages': {k.replace('pct_', ''): base.get(k)
                                for k in ('pct_present', 'pct_late', 'pct_excused', 'pct_absent')},
                'rate': base.get('rate'),
                'session_days': base.get('session_days'),
                'people_total': base.get('people_total'),
                'people_filtered': base.get('people_filtered'),
                'people_avg': base.get('people_avg'),
            },
            'monthly': base.get('monthly') or [],
            'month_cols': base.get('month_cols') or [],
            'sources': base.get('sources') or [],
            'chart': base.get('chart') or [],
            'chart_mode': base.get('chart_mode'),
            'page': base.get('page', 1),
            'pages': base.get('pages', 1),
            'people': [_person(p) for p in (base.get('people') or [])],
        }

    return {
        'period': {
            'from': ctx['start'].isoformat(),
            'to': ctx['end'].isoformat(),
            'days': ctx['days_span'],
            'today': today.isoformat(),
        },
        'scope': {
            'circle_id': ctx['circle'].id if ctx.get('circle') else None,
            'circle_name': ctx['circle'].name if ctx.get('circle') else None,
        },
        'sort': ctx.get('sort'),
        'students': block(students),
        'staff': block(staff),
        'sabr': sabr,
    }
