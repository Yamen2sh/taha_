"""
المحرّك العام للمساعد الإحصائي: أي سؤال عن بيانات النظام ⇒ «استعلام» منظّم ⇒ جدول/رقم/رسم.

المحرّك المخصّص (ai_query.run_spec) يبقى للنسب المركّبة (نسبة الحضور = (حاضر+متأخر)÷(أيام الدوام−إذن)…).
أما بقية الأسئلة (عدّ، توزيع، قوائم، دورات، حضور الأساتذة، تقديرات التسميع، المفصولون…) فيغطيها هذا الملف.

مبدأ الأمان (لم يتغيّر): النموذج لا يكتب SQL ولا يرى بيانات الطلاب.
  • يرسل مواصفة JSON فقط؛ كل حقل/دالة/عملية تُتحقَّق من قوائم مسموحة هنا.
  • التنفيذ بـ Django ORM (قيم مُمرَّرة كمعاملات، لا نصوص SQL)، بسقف صفوف، وأرقام الهواتف خارج السجلّ.

بنية الاستعلام (query):
  entity        students | attendance | recitations | sabr | course_students | course_attendance |
                teachers | circles | courses | teacher_attendance | course_teacher_attendance | teacher_daily_attendance
  filters       [{field, op, value}]  (كلها يجب أن تتحقق؛ العمليات من ai_fields + in_period للتواريخ)
  group_by      [{field, bucket?}]    حتى بُعدين؛ bucket للتواريخ: day|week|month|year|weekday
  aggregations  [{fn, field?, label?}] fn = count|count_distinct|sum|avg|min|max
  columns       للقوائم (بلا تجميع)
  having        [{target, op, value}] شروط على نتائج التجميع
  sort          [{by, dir}]            limit    period | date_from/date_to    view   title

كيف تُضاف معلومة جديدة؟
  حقل جديد (نص/رقم/تاريخ/نعم-لا/خيارات) في نموذج كيان مسجَّل ⇒ يُكتشف تلقائياً بعنوانه (verbose_name).
  معلومة محسوبة ⇒ QField بـ expr. كيان جديد ⇒ استدعاء add() في entities().
"""
import datetime
import math
from dataclasses import dataclass, field as dc_field
from functools import lru_cache
from typing import Any, Callable, Optional

from django.db import models
from django.db.models import (Avg, BooleanField, Case, Count, ExpressionWrapper, F, IntegerField, Max, Min, Q,
                              Sum, Value, When)
from django.db.models.functions import ExtractIsoWeekDay, ExtractYear, TruncDay, TruncMonth, TruncWeek, TruncYear

from . import ai_fields, ai_periods

MAX_LIMIT = 500
DEFAULT_LIMIT = 50
SERIES_LIMIT = 200              # السقف الافتراضي حين يكون التجميع زمنياً (سلسلة زمنية كاملة)
MAX_FILTERS = 8
MAX_GROUPS = 2
MAX_AGGS = 6
MAX_HAVING = 3
MAX_COLUMNS = 8

VIEWS = ('table', 'number', 'bar', 'line', 'pie')
BUCKETS = {'day': 'يومياً', 'week': 'أسبوعياً (يبدأ الاثنين)', 'month': 'شهرياً', 'year': 'سنوياً',
           'weekday': 'حسب يوم الأسبوع'}
AGG_FNS = {'count': 'العدد', 'count_distinct': 'العدد المميَّز', 'sum': 'المجموع', 'avg': 'المتوسط',
           'min': 'الأدنى', 'max': 'الأعلى'}
_AGG_ALIASES = {'count': 'count', 'total': 'sum', 'sum': 'sum', 'avg': 'avg', 'average': 'avg', 'mean': 'avg',
                'min': 'min', 'max': 'max', 'count_distinct': 'count_distinct', 'distinct': 'count_distinct',
                'unique': 'count_distinct'}
_OP_ALIASES = {'=': 'eq', '==': 'eq', '!=': 'ne', '<>': 'ne', '>': 'gt', '>=': 'gte', '<': 'lt', '<=': 'lte',
               'equals': 'eq', 'like': 'contains', 'in_period': 'in_period', 'between_period': 'in_period'}
HAVING_OPS = {'>': 'gt', '>=': 'gte', '<': 'lt', '<=': 'lte', '==': 'exact'}
_HAVING_ALIASES = {'gt': '>', 'gte': '>=', 'lt': '<', 'lte': '<=', 'eq': '==', '=': '==', '==': '==', '>': '>',
                   '>=': '>=', '<': '<', '<=': '<='}
HAVING_LABELS = {'>': 'أكبر من', '>=': 'لا يقل عن', '<': 'أصغر من', '<=': 'لا يزيد عن', '==': 'يساوي'}
_NO_VALUE_OPS = ('empty', 'not_empty', 'is_true', 'is_false')
WEEKDAYS = {1: 'الاثنين', 2: 'الثلاثاء', 3: 'الأربعاء', 4: 'الخميس', 5: 'الجمعة', 6: 'السبت', 7: 'الأحد'}
STATE_CHOICES = [('active', 'نشط (في حلقة)'), ('parked', 'في الحاوية المؤقتة'),
                 ('waiting', 'في قائمة الانتظار'), ('withdrawn', 'مفصول')]

# حقول لا تدخل الاكتشاف التلقائي: معرّفات ونظامية وهواتف وملاحظات حرّة وروابط (خصوصية)
_SKIP_AUTO = {
    'id', 'updated_at', 'created_at', 'recorded_at', 'phone', 'phone_alt1', 'phone_alt2', 'phone_label',
    'phone_alt1_label', 'phone_alt2_label', 'phone_order', 'notes', 'whatsapp_group_invite', 'partner_name',
    'parked_at', 'waiting_since', 'substitute_date', 'birth_date',
}


# ───────────────────────── التعريفات ─────────────────────────

@dataclass
class QField:
    key: str
    label: str
    type: str                                   # text | number | date | bool | choice
    path: str = ''                              # مسار ORM لعمود (أو '' إن كان expr)
    expr: Optional[Callable] = None             # expr(today) ⇒ تعبير ORM يُعلَّق باسم a_<key>
    choices: list = dc_field(default_factory=list)
    pii: str = ''                               # student | teacher — اسم شخص (يُستعار قبل إرساله للنموذج)
    ids: str = ''                               # مسار معرّف يُضاف للتجميع حتى لا يندمج اسمان متطابقان
    dt: bool = False                            # DateTimeField (يُقارَن بـ __date)
    hint: str = ''

    @property
    def ops(self):
        ops = list(ai_fields.OPS_BY_TYPE[self.type])
        if self.type == 'date':
            ops.append('in_period')
        return ops


@dataclass
class Entity:
    key: str
    label: str
    desc: str
    model: Any
    fields: list
    columns: list                               # أعمدة القائمة الافتراضية
    date_field: str = ''                        # حقل التاريخ الذي تُطبَّق عليه الفترة
    base: Optional[Callable] = None             # () ⇒ QuerySet
    scope: Optional[Q] = None                   # النطاق الافتراضي (الطلاب النشطون فقط)
    state_key: str = ''                         # ذكره في فلتر يُلغي النطاق الافتراضي
    notes: list = dc_field(default_factory=list)


def _state_expr(p):
    return Case(
        When(**{p + 'withdrawn_at__isnull': False}, then=Value('withdrawn')),
        When(**{p + 'parked_at__isnull': False}, then=Value('parked')),
        When(**{p + 'circle__isnull': True}, then=Value('waiting')),
        default=Value('active'), output_field=models.CharField(max_length=10))


def _scope(p):
    """النطاق الافتراضي: الموزَّعون فعلاً على حلقات (لا مفصول ولا موقوف ولا منتظر) — كما في صفحات الإحصائيات."""
    return Q(**{p + 'withdrawn_at__isnull': True, p + 'parked_at__isnull': True, p + 'circle__isnull': False})


def _student_ref(p):
    """حقول الطالب المنسَّقة لكيان يصل إليه عبر المسار p ('' للطلاب أنفسهم، 'student__' لسجلاته)."""
    def age(today):
        return ExpressionWrapper(Value(today.year) - ExtractYear(p + 'birth_date'), output_field=IntegerField())

    return [
        QField('student_name', 'اسم الطالب', 'text', p + 'name', pii='student', ids=p + 'id'),
        QField('circle_name', 'اسم الحلقة', 'text', p + 'circle__name', ids=p + 'circle_id'),
        QField('teacher_name', 'اسم أستاذ الحلقة', 'text', p + 'circle__teacher__name', pii='teacher',
               ids=p + 'circle__teacher_id'),
        QField('student_age', 'عمر الطالب (بالسنوات)', 'number', expr=age, hint='من سنة الميلاد'),
        QField('student_state', 'حالة الطالب', 'choice', expr=lambda today: _state_expr(p), choices=STATE_CHOICES,
               hint='الافتراضي: النشطون فقط؛ اذكرها في فلتر لتشمل المفصولين/المنتظرين'),
    ]


def _has_phone():
    return QField('has_phone', 'له رقم هاتف مسجَّل', 'bool', expr=lambda today: Case(
        When(~Q(phone=''), then=Value(True)), default=Value(False), output_field=BooleanField()))


def _auto(model, taken):
    """حقول النموذج البسيطة تُكتشف تلقائياً (اسم الحقل ⇒ مفتاح، verbose_name ⇒ العنوان)."""
    out = []
    for f in model._meta.get_fields():
        if (not getattr(f, 'concrete', False) or f.many_to_many or f.is_relation
                or f.name in _SKIP_AUTO or f.name in taken):
            continue
        ftype = ai_fields._simple_type(f)
        if ftype is None:
            continue
        choices = [(str(v), str(n)) for v, n in f.choices] if ftype == 'choice' else []
        out.append(QField(f.name, str(getattr(f, 'verbose_name', f.name)), ftype, f.name, choices=choices,
                          dt=isinstance(f, models.DateTimeField)))
    return out


@lru_cache(maxsize=1)
def entities():
    """سجلّ الكيانات (يُبنى عند أول استعمال لأن النماذج لا تُستورد وقت تحميل الوحدة)."""
    from . import models as m

    registry = {}

    def add(key, label, desc, model, fields, columns, date_field='', base=None, scope=None, state_key='', notes=()):
        taken = {f.path for f in fields if f.path}
        seen, merged = set(), []
        for f in fields + _auto(model, taken):
            if f.key not in seen:
                seen.add(f.key)
                merged.append(f)
        registry[key] = Entity(
            key, label, desc, model, merged, [c for c in columns if c in seen],
            date_field if date_field in seen else '', base or model.objects.all, scope, state_key, list(notes))

    teacher_name = lambda path, ids: QField('teacher_name', 'اسم الأستاذ', 'text', path, pii='teacher', ids=ids)   # noqa: E731
    course_name = lambda path, ids: QField('course_name', 'اسم الدورة', 'text', path, ids=ids)                       # noqa: E731
    circle_name = lambda path, ids: QField('circle_name', 'اسم الحلقة', 'text', path, ids=ids)                       # noqa: E731
    students_note = 'الافتراضي: الطلاب الموزَّعون على حلقات فقط (بلا مفصولين ولا منتظرين ولا موقوفين)'

    add('students', 'الطلاب', 'سجلّ الطلاب: صف لكل طالب (العمر، الحلقة، تاريخ الانضمام، الفصل وسببه…).',
        m.Student,
        _student_ref('') + [
            QField('birth_year', 'سنة الميلاد', 'number', expr=lambda today: ExtractYear('birth_date')),
            _has_phone()],
        ['student_name', 'circle_name', 'teacher_name', 'student_age'],
        date_field='joined_at', scope=_scope(''), state_key='student_state', notes=[students_note])

    add('attendance', 'حضور الطلاب', 'سجلّ حضور الطلاب اليومي: صف لكل (طالب، يوم) وحالته حاضر/تأخر/إذن/غائب.',
        m.Attendance, _student_ref('student__'), ['date', 'student_name', 'circle_name', 'status'],
        date_field='date', scope=_scope('student__'), state_key='student_state', notes=[students_note])

    add('recitations', 'التسميع', 'سجلّ التسميع: صف لكل تسميعة (النوع، التقدير، الصفحات…). بلا سجلات «المُسرَد له».',
        m.Recitation,
        _student_ref('student__') + [QField(
            'pages', 'عدد الصفحات', 'number', hint='من صفحة إلى صفحة (يُهمل الجزء من الصفحة)',
            expr=lambda today: Case(
                When(from_page__isnull=False, to_page__isnull=False, then=F('to_page') - F('from_page') + 1),
                default=Value(None, output_field=IntegerField()), output_field=IntegerField()))],
        ['date', 'student_name', 'circle_name', 'kind', 'grade', 'from_page', 'to_page'],
        date_field='date', base=lambda: m.Recitation.objects.exclude(partner_role='listener'),
        scope=_scope('student__'), state_key='student_state', notes=[students_note])

    add('sabr', 'السبر', 'سجلّ السبر (الاختبار): صف لكل مرة سبر.', m.Sabr, _student_ref('student__'),
        ['date', 'student_name', 'circle_name'], date_field='date', scope=_scope('student__'),
        state_key='student_state', notes=[students_note])

    add('course_students', 'المشاركون في الدورات', 'من اشترك في أي دورة أو درس إضافي: صف لكل (دورة، طالب).',
        m.Course.students.through, [course_name('course__name', 'course_id')] + _student_ref('student__'),
        ['course_name', 'student_name', 'circle_name'], scope=_scope('student__'), state_key='student_state',
        notes=[students_note])

    add('course_attendance', 'حضور الدورات', 'حضور الطلاب في الدورات والدروس الإضافية: صف لكل (طالب، دورة، يوم).',
        m.CourseAttendance, [course_name('course__name', 'course_id')] + _student_ref('student__'),
        ['date', 'course_name', 'student_name', 'status'], date_field='date', scope=_scope('student__'),
        state_key='student_state', notes=[students_note])

    add('teachers', 'الأساتذة', 'سجلّ الأساتذة: صف لكل أستاذ.', m.Teacher,
        [teacher_name('name', 'id'), _has_phone()], ['teacher_name'])

    add('circles', 'الحلقات', 'سجلّ الحلقات: صف لكل حلقة وأستاذها.', m.Circle,
        [circle_name('name', 'id'), teacher_name('teacher__name', 'teacher_id')], ['circle_name', 'teacher_name'])

    add('courses', 'الدورات', 'سجلّ الدورات والدروس الإضافية: صف لكل دورة.', m.Course,
        [course_name('name', 'id')], ['course_name', 'description'])

    add('teacher_attendance', 'حضور الأساتذة في الحلقات', 'حضور الأساتذة اليومي في حلقاتهم: صف لكل (أستاذ، حلقة، يوم).',
        m.TeacherAttendance, [teacher_name('teacher__name', 'teacher_id'), circle_name('circle__name', 'circle_id')],
        ['date', 'teacher_name', 'circle_name', 'status'], date_field='date')

    add('course_teacher_attendance', 'حضور أساتذة الدورات', 'حضور محاضري الدورات: صف لكل (أستاذ، دورة، يوم).',
        m.CourseTeacherAttendance,
        [teacher_name('teacher__name', 'teacher_id'), course_name('course__name', 'course_id')],
        ['date', 'course_name', 'teacher_name', 'status'], date_field='date')

    add('teacher_daily_attendance', 'التفقد العام للأساتذة', 'التفقد العام اليومي للأستاذ (مستقل عن الحلقات).',
        m.TeacherDailyAttendance, [teacher_name('teacher__name', 'teacher_id')],
        ['date', 'teacher_name', 'status'], date_field='date')

    return registry


def entity_keys():
    return list(entities())


# ───────────────────────── للبرومت ─────────────────────────

def catalog_text():
    """فهرس الكيانات وحقولها بصيغة نصية للبرومت — يتجدد تلقائياً مع أي حقل أو كيان جديد."""
    lines = []
    for ent in entities().values():
        head = f'• {ent.key} — {ent.label}: {ent.desc}'
        if ent.date_field:
            head += f' (الفترة تُطبَّق على: {ent.date_field})'
        lines.append(head)
        parts = []
        for f in ent.fields:
            text = f'{f.key}: {f.label} [{ai_fields.TYPE_LABELS[f.type].split()[0]}]'
            if f.type == 'choice' and f.choices:
                text += ' {' + '، '.join(f'{v}={n}' for v, n in f.choices) + '}'
            if f.hint:
                text += f' ({f.hint})'
            parts.append(text)
        lines.append('    ' + ' · '.join(parts))
    return '\n'.join(lines)


def ui_catalog():
    """كتالوج الكيانات والحقول والفترات للعملاء (تطبيق الجوال) — نفس ما يراه النموذج."""
    return {
        'entities': [{
            'key': e.key, 'label': e.label, 'description': e.desc, 'date_field': e.date_field, 'notes': e.notes,
            'default_columns': e.columns,
            'fields': [{'key': f.key, 'label': f.label, 'type': f.type, 'ops': f.ops, 'person_name': bool(f.pii),
                        'choices': [{'value': v, 'label': n} for v, n in f.choices]} for f in e.fields],
        } for e in entities().values()],
        'periods': [{'key': k, 'label': v} for k, v in ai_periods.PERIODS.items()],
        'buckets': [{'key': k, 'label': v} for k, v in BUCKETS.items()],
        'aggregations': [{'key': k, 'label': v} for k, v in AGG_FNS.items()],
        'views': list(VIEWS),
    }


# ───────────────────────── التحقق ─────────────────────────

def _norm(s):
    return ai_fields._norm(s).replace(' ', '_')


def _listify(v):
    return list(v) if isinstance(v, (list, tuple)) else []


def _find_field(fields, value):
    """حقل بمفتاحه أو بعنوانه العربي (بعد توحيد الهمزات)."""
    if not isinstance(value, str) or not value.strip():
        return None
    if value in fields:
        return fields[value]
    n = _norm(value)
    for f in fields.values():
        if _norm(f.key) == n or _norm(f.label) == n:
            return f
    return None


def _iso(v):
    return ai_fields._parse_date(v)


def _int_in(v, lo, hi):
    try:
        if v is None or str(v).strip() == '':
            return None
        n = int(float(v))
    except (TypeError, ValueError, OverflowError):
        return None
    return n if lo <= n <= hi else None


def _available(fields):
    return '، '.join(fields)


def _coerce_filter(f, op, value):
    """قيمة الفلتر المنظَّفة، أو ValueError برسالة عربية قابلة لإعادتها للنموذج."""
    if op in _NO_VALUE_OPS:
        return None
    if op == 'in_period':
        key = str(value or '').strip()
        if key not in ai_periods.PERIODS or key == 'all':
            raise ValueError(f'الفترة «{key[:30]}» غير معروفة؛ المفاتيح: ' + '، '.join(k for k in ai_periods.PERIODS if k != 'all'))
        return key
    if f.type == 'text':
        v = str(value).strip()[:80] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ''
        if not v:
            raise ValueError(f'فلتر «{f.label}» بلا قيمة')
        return v
    if f.type == 'number':
        try:
            v = float(str(value).strip().replace(',', '.')) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None
        except ValueError:
            v = None
        if v is None or not math.isfinite(v) or abs(v) > 1e9:
            raise ValueError(f'قيمة «{f.label}» ليست رقماً صالحاً')
        return int(v) if v == int(v) else v
    if f.type == 'date':
        d = _iso(value)
        if d is None:
            raise ValueError(f'تاريخ «{f.label}» غير صالح (YYYY-MM-DD)')
        return d.isoformat()
    # choice: القيمة أو اسمها العربي
    text = str(value or '').strip()
    for v, name in f.choices:
        if text == v or _norm(text) == _norm(name) or _norm(text) == _norm(v):
            return v
    raise ValueError(f'قيمة «{f.label}» غير معروفة؛ القيم: ' + '، '.join(f'{v}={n}' for v, n in f.choices))


def _resolve_target(token, labels, count):
    """هدف having/sort بين التجميعات: تسمية، أو agg0/a0 بالترتيب؛ يعيد الفهرس أو None."""
    if token is None:
        return None
    if isinstance(token, int) and not isinstance(token, bool):
        return token if 0 <= token < count else None
    text = str(token).strip()
    n = _norm(text)
    for i, label in enumerate(labels):
        if _norm(label) == n:
            return i
    for prefix in ('agg', 'a'):
        if n.startswith(prefix) and n[len(prefix):].isdigit():
            i = int(n[len(prefix):])
            return i if 0 <= i < count else None
    return None


def validate_query(raw, today):
    """
    ينظّف استعلاماً خاماً (من النموذج أو من سجلّ الأسئلة). يعيد (clean | None، تحذيرات، أخطاء).
    الأخطاء = ما غيّر معنى الاستعلام (حقل غير موجود…) فتُعاد للنموذج ليصلحها؛ التحذيرات تعديلات طفيفة.
    """
    warns, errors = [], []
    raw = raw if isinstance(raw, dict) else {}
    q = raw.get('query') if isinstance(raw.get('query'), dict) else raw

    def pick(key):
        v = q.get(key)
        return v if v not in (None, '', []) else raw.get(key)

    ents = entities()
    wanted = pick('entity')
    ent = ents.get(wanted) if isinstance(wanted, str) else None
    if ent is None and isinstance(wanted, str):
        n = _norm(wanted)
        ent = next((e for e in ents.values() if _norm(e.key) == n or _norm(e.label) == n), None)
    if ent is None:
        errors.append(f'الكيان «{str(wanted)[:30]}» غير موجود؛ المتاح: ' + '، '.join(ents))
        return None, warns, errors
    fields = {f.key: f for f in ent.fields}
    avail = f'الحقول المتاحة للكيان {ent.key}: ' + _available(fields)

    # ── الفلاتر
    filters = []
    for item in _listify(pick('filters')):
        if len(filters) >= MAX_FILTERS:
            warns.append(f'تم الاكتفاء بأول {MAX_FILTERS} فلاتر')
            break
        if not isinstance(item, dict):
            continue
        f = _find_field(fields, item.get('field'))
        if f is None:
            errors.append(f'حقل الفلتر «{str(item.get("field"))[:30]}» غير موجود. {avail}')
            continue
        op = str(item.get('op') or '').strip().lower()
        op = _OP_ALIASES.get(op, op)
        value = item.get('value')
        if f.type == 'bool':                          # صيغة ودّية: eq/ne مع true/false
            truthy = str(value).strip().lower() in ('true', '1', 'yes', 'نعم', '')
            if op in ('', 'eq', 'is_true', 'is_false'):
                op = 'is_false' if (op == 'is_false' or (op == 'eq' and not truthy)) else 'is_true'
            elif op == 'ne':
                op = 'is_false' if truthy else 'is_true'
        if op not in f.ops:
            errors.append(f'العملية «{op[:20]}» لا تصلح لحقل «{f.label}»؛ المسموح: ' + '، '.join(f.ops))
            continue
        try:
            v = _coerce_filter(f, op, value)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        filters.append({'field': f.key, 'op': op, 'value': v})

    # ── التجميع
    groups = []
    for item in _listify(pick('group_by')):
        if len(groups) >= MAX_GROUPS:
            warns.append('تم الاكتفاء بأول بُعدَي تجميع')
            break
        item = {'field': item} if isinstance(item, str) else item
        if not isinstance(item, dict):
            continue
        f = _find_field(fields, item.get('field'))
        if f is None:
            errors.append(f'حقل التجميع «{str(item.get("field"))[:30]}» غير موجود. {avail}')
            continue
        bucket = str(item.get('bucket') or '').strip().lower()
        if f.type == 'date':
            if bucket and bucket not in BUCKETS:
                warns.append(f'الفترة الزمنية «{bucket[:20]}» غير معروفة فاستُعمل التجميع اليومي')
            bucket = bucket if bucket in BUCKETS else 'day'
        else:
            if bucket:
                warns.append('التجميع الزمني للتواريخ فقط فتم تجاهله')
            bucket = ''
        if not any(g['field'] == f.key and g['bucket'] == bucket for g in groups):
            groups.append({'field': f.key, 'bucket': bucket})

    # ── الدوال
    aggs = []
    for item in _listify(pick('aggregations')):
        if len(aggs) >= MAX_AGGS:
            warns.append(f'تم الاكتفاء بأول {MAX_AGGS} دوال')
            break
        item = {'fn': item} if isinstance(item, str) else item
        if not isinstance(item, dict):
            continue
        fn = _AGG_ALIASES.get(str(item.get('fn') or 'count').strip().lower())
        if fn is None:
            errors.append(f'الدالة «{str(item.get("fn"))[:20]}» غير مدعومة؛ المتاح: ' + '، '.join(AGG_FNS))
            continue
        f = _find_field(fields, item.get('field')) if item.get('field') else None
        if fn != 'count' and f is None:
            errors.append(f'الدالة {fn} تحتاج حقلاً صالحاً في field. {avail}')
            continue
        if fn in ('sum', 'avg') and f.type != 'number':
            errors.append(f'الدالة {fn} للحقول الرقمية فقط، و«{f.label}» ليس رقمياً')
            continue
        if fn in ('min', 'max') and f.type not in ('number', 'date'):
            errors.append(f'الدالة {fn} للأرقام والتواريخ فقط، و«{f.label}» ليس منها')
            continue
        label = str(item.get('label') or '').strip()[:40]
        if not label:
            label = AGG_FNS[fn] if f is None or fn == 'count' else f'{AGG_FNS[fn]}: {f.label}'
        aggs.append({'fn': fn, 'field': f.key if f else '', 'label': label})
    used = set()
    for a in aggs:                                           # تسميات فريدة
        base, n = a['label'], 2
        while a['label'] in used:
            a['label'] = f'{base} ({n})'
            n += 1
        used.add(a['label'])

    # ── القائمة (بلا تجميع) أو العدّ الافتراضي
    columns = []
    if not groups and not aggs:
        for key in _listify(pick('columns')):
            f = _find_field(fields, key)
            if f is None:
                warns.append(f'تم تجاهل عمود غير موجود: {str(key)[:30]}')
            elif f.key not in columns and len(columns) < MAX_COLUMNS:
                columns.append(f.key)
        columns = columns or list(ent.columns) or [next(iter(fields))]
    elif not aggs:
        aggs = [{'fn': 'count', 'field': '', 'label': AGG_FNS['count']}]

    # ── having
    having = []
    labels = [a['label'] for a in aggs]
    for item in _listify(pick('having')):
        if not groups:
            warns.append('الشروط على النتائج تحتاج تجميعاً فتم تجاهلها')
            break
        if len(having) >= MAX_HAVING:
            break
        if not isinstance(item, dict):
            continue
        idx = _resolve_target(item.get('target'), labels, len(aggs))
        if idx is None and 'agg' in item:                       # الصيغة المنظَّفة (إعادة تشغيل من السجلّ)
            idx = _resolve_target(item.get('agg'), labels, len(aggs))
        if idx is None and item.get('target') in (None, '') and 'agg' not in item and len(aggs) == 1:
            idx = 0
        op = _HAVING_ALIASES.get(str(item.get('op') or '').strip().lower())
        try:
            value = float(item.get('value'))
        except (TypeError, ValueError, OverflowError):
            value = None
        if idx is None or op is None or value is None or not math.isfinite(value) or abs(value) > 1e9:
            errors.append('شرط على النتائج غير صالح: target يجب أن يطابق تسمية إحدى الدوال، و op من > >= < <= ==، و value رقم')
            continue
        having.append({'agg': idx, 'op': op, 'value': int(value) if value == int(value) else value})

    # ── الفرز
    sort = []
    for item in _listify(pick('sort')):
        if len(sort) >= 2:
            break
        item = {'by': item} if isinstance(item, str) else item
        if not isinstance(item, dict):
            continue
        by = item.get('by')
        direction = 'asc' if str(item.get('dir') or '').lower() == 'asc' else 'desc'
        pos = None
        bound = {'a': len(aggs), 'g': len(groups), 'c': len(columns)}
        if item.get('kind') in bound and isinstance(item.get('i'), int) and 0 <= item['i'] < bound[item['kind']]:
            pos = {'kind': item['kind'], 'i': item['i']}        # الصيغة المنظَّفة (إعادة تشغيل من السجلّ)
        elif groups:
            idx = _resolve_target(by, labels, len(aggs))
            if idx is not None:
                pos = {'kind': 'a', 'i': idx}
            else:
                f = _find_field(fields, by)
                gi = next((i for i, g in enumerate(groups) if f and g['field'] == f.key), None)
                if gi is not None:
                    pos = {'kind': 'g', 'i': gi}
        else:
            f = _find_field(fields, by)
            if f is not None and f.key in columns:
                pos = {'kind': 'c', 'i': columns.index(f.key)}
        if pos is None:
            warns.append(f'تم تجاهل ترتيب غير صالح: {str(by)[:30]}')
            continue
        sort.append({**pos, 'dir': direction})
    if not sort:
        if groups:
            time_gi = next((i for i, g in enumerate(groups) if g['bucket']), None)
            sort = [{'kind': 'g', 'i': time_gi, 'dir': 'asc'}] if time_gi is not None else [{'kind': 'a', 'i': 0, 'dir': 'desc'}]
        elif columns and ent.date_field in columns:
            sort = [{'kind': 'c', 'i': columns.index(ent.date_field), 'dir': 'desc'}]
        elif columns:
            sort = [{'kind': 'c', 'i': 0, 'dir': 'asc'}]
        # حسابات بلا تجميع (رقم واحد): لا ترتيب

    limit = _int_in(pick('limit'), 1, MAX_LIMIT) or (SERIES_LIMIT if any(g['bucket'] for g in groups) else DEFAULT_LIMIT)

    # ── الفترة
    d_from, d_to = _iso(pick('date_from')), _iso(pick('date_to'))
    period = str(pick('period') or '').strip()
    period = period if period in ai_periods.PERIODS and period != 'all' else ''
    if d_from or d_to:
        if period and ai_periods.resolve_period(period, today) != (d_from, d_to):
            period = ''                               # تواريخ صريحة تغلب مفتاح الفترة (إلا إن طابقتها)
    elif period:
        rng = ai_periods.resolve_period(period, today)
        if rng:
            d_from, d_to = rng
        else:
            period = ''
    if d_to and d_to > today:
        d_to = today
    if d_from and d_from > today:
        d_from = today
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from
    if (d_from or d_to) and not ent.date_field:
        warns.append(f'الكيان «{ent.label}» بلا حقل تاريخ فتم تجاهل الفترة')
        d_from = d_to = None
        period = ''

    # ── العرض
    view = str(pick('view') or '').strip().lower()
    view = view if view in VIEWS else ''
    if not groups:
        if aggs:                                      # صف واحد من الحسابات ⇒ رقم
            if view in ('bar', 'line', 'pie'):
                warns.append('الرسم يحتاج تجميعاً فعُرض الناتج كرقم')
            view = 'number'
        else:                                         # قائمة
            view = 'table'
    else:
        if view == 'number':
            view = 'table'
        if view in ('bar', 'line', 'pie') and len(groups) != 1:
            warns.append('الرسم يحتاج بُعد تجميع واحداً فعُرض الناتج جدولاً')
            view = 'table'
        if view == 'line' and not groups[0]['bucket']:
            view = 'bar'                              # الخط للسلاسل الزمنية فقط
        view = view or 'table'

    clean = {
        'mode': 'query', 'entity': ent.key, 'filters': filters, 'group_by': groups, 'aggregations': aggs,
        'columns': columns, 'having': having, 'sort': sort, 'limit': limit,
        'date_from': d_from.isoformat() if d_from else None, 'date_to': d_to.isoformat() if d_to else None,
        'period': period, 'view': view, 'title': str(pick('title') or '').strip()[:80],
    }
    return clean, warns, errors


# ───────────────────────── الوصف ─────────────────────────

def _group_label(f, bucket):
    return f.label + (f' ({BUCKETS[bucket]})' if bucket else '')


def describe_query(q):
    """جملة «كيف فهمتُ سؤالك» تُبنى من الاستعلام المنظَّف (لا من كلام النموذج)."""
    ent = entities()[q['entity']]
    fields = {f.key: f for f in ent.fields}
    parts = [f'الكيان: {ent.label}']
    if q['date_from'] or q['date_to']:
        name = ai_periods.label(q['period']) if q.get('period') else f'من {q["date_from"] or "البداية"} إلى {q["date_to"] or "اليوم"}'
        field_label = fields[ent.date_field].label if ent.date_field in fields else ''
        parts.append(f'الفترة: {name}' + (f' (حسب {field_label})' if field_label else ''))
    for fl in q['filters']:
        f = fields[fl['field']]
        if fl['op'] in ('empty', 'not_empty', 'is_true', 'is_false'):
            parts.append(f'{f.label}: {ai_fields.op_label(f.type, fl["op"])}')
        elif fl['op'] == 'in_period':
            parts.append(f'{f.label}: {ai_periods.label(fl["value"])}')
        else:
            val = dict(f.choices).get(fl['value'], fl['value']) if f.type == 'choice' else fl['value']
            parts.append(f'{f.label} {ai_fields.op_label(f.type, fl["op"])} {val}')
    if q['group_by']:
        parts.append('التجميع: ' + ' ثم '.join(_group_label(fields[g['field']], g['bucket']) for g in q['group_by']))
        parts.append('الحساب: ' + '، '.join(a['label'] for a in q['aggregations']))
    elif q['aggregations']:
        parts.append('الحساب: ' + '، '.join(a['label'] for a in q['aggregations']))
    else:
        parts.append('قائمة: ' + '، '.join(fields[c].label for c in q['columns']))
    labels = [a['label'] for a in q['aggregations']]
    for h in q['having']:
        parts.append(f'{labels[h["agg"]]} {HAVING_LABELS[h["op"]]} {h["value"]}')
    if q['sort']:
        s = q['sort'][0]
        name = (labels[s['i']] if s['kind'] == 'a' else
                _group_label(fields[q['group_by'][s['i']]['field']], q['group_by'][s['i']]['bucket']) if s['kind'] == 'g'
                else fields[q['columns'][s['i']]].label)
        parts.append(f'الترتيب: {name} {"تصاعدياً" if s["dir"] == "asc" else "تنازلياً"}')
    if q['group_by'] or not q['aggregations']:
        parts.append(f'أول {q["limit"]}')
    return ' · '.join(parts)


# ───────────────────────── التنفيذ ─────────────────────────

def _bucket_expr(lookup, bucket):
    return {'day': TruncDay, 'week': TruncWeek, 'month': TruncMonth, 'year': TruncYear,
            'weekday': ExtractIsoWeekDay}[bucket](lookup)


def _agg_expr(fn, f, lookup):
    if fn == 'count':
        return Count('pk')
    if fn == 'count_distinct':
        return Count(f.ids or lookup, distinct=True)
    return {'sum': Sum, 'avg': Avg, 'min': Min, 'max': Max}[fn](lookup)


def _filter_q(f, fl, lookup, today):
    op, v = fl['op'], fl['value']
    date_lookup = lookup + '__date' if (f.type == 'date' and f.dt) else lookup
    if f.type == 'date' and op in ('eq', 'gt', 'gte', 'lt', 'lte'):
        v = datetime.date.fromisoformat(v)
    if op == 'contains':
        return Q(**{lookup + '__icontains': v})
    if op == 'not_contains':
        return ~Q(**{lookup + '__icontains': v})
    if op == 'eq':
        return Q(**{(lookup + '__iexact') if f.type == 'text' else date_lookup: v})
    if op == 'ne':
        return ~Q(**{(lookup + '__iexact') if f.type == 'text' else date_lookup: v})
    if op in ('gt', 'gte', 'lt', 'lte'):
        return Q(**{f'{date_lookup}__{op}': v})
    if op == 'empty':
        cond = Q(**{lookup + '__isnull': True})
        return (cond | Q(**{lookup: ''})) if f.type == 'text' else cond
    if op == 'not_empty':
        cond = Q(**{lookup + '__isnull': False})
        return (cond & ~Q(**{lookup: ''})) if f.type == 'text' else cond
    if op == 'is_true':
        return Q(**{lookup: True})
    if op == 'is_false':
        return Q(**{lookup: False})
    if op == 'in_period':
        rng = ai_periods.resolve_period(v, today)
        return Q(**{f'{date_lookup}__gte': rng[0], f'{date_lookup}__lte': rng[1]}) if rng else Q()
    return Q()


def _as_date(v):
    if isinstance(v, datetime.datetime):
        from django.utils import timezone
        if timezone.is_aware(v):
            v = timezone.localtime(v)
        return v.date()
    return v


def _num(v):
    if v is None:
        return None
    v = float(v)
    if not math.isfinite(v):
        return None
    v = round(v, 1)
    return int(v) if v == int(v) else v


def _cell(f, v):
    """قيمة خلية لحقل (قائمة بلا تجميع)."""
    if v is None or (v == '' and f.type == 'choice'):
        return None
    if f.type == 'bool':
        return 'نعم' if v else 'لا'
    if f.type == 'choice':
        return dict(f.choices).get(str(v), str(v))
    if f.type == 'date':
        return _as_date(v).isoformat()
    if f.type == 'number':
        return _num(v)
    return str(v)


def _group_cell(f, bucket, v):
    if v is None or (v == '' and f.type in ('choice', 'text')):
        return 'غير محدد'
    if bucket == 'weekday':
        return WEEKDAYS.get(int(v), str(v))
    if bucket:
        d = _as_date(v)
        return {'month': f'{d.year:04d}-{d.month:02d}', 'year': f'{d.year:04d}'}.get(bucket, d.isoformat())
    if f.type == 'bool':
        return 'نعم' if v else 'لا'
    if f.type == 'choice':
        return dict(f.choices).get(str(v), str(v))
    if f.type == 'date':
        return _as_date(v).isoformat()
    if f.type == 'number':
        return _num(v)
    return str(v)


def _kind_of(values):
    nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if values and all(v is None or isinstance(v, (int, float)) for v in values):
        return 'int' if all(float(v).is_integer() for v in nums) else 'num'
    return 'text'


def run_query(q, today):
    """ينفّذ استعلاماً منظَّفاً (من validate_query) ويعيد نتيجة بنفس شكل run_spec + view."""
    ent = entities()[q['entity']]
    fields = {f.key: f for f in ent.fields}
    ann = {}

    def look(f):
        if f.expr is None:
            return f.path
        alias = 'a_' + f.key
        if alias not in ann:
            ann[alias] = f.expr(today)
        return alias

    # ── التخطيط: كل ما سيُستعمل من حقول يُحلَّل أولاً ثم تُعلَّق التعبيرات دفعة واحدة
    conds = []
    state_filtered = bool(ent.state_key) and any(fl['field'] == ent.state_key for fl in q['filters'])
    if ent.scope is not None and not state_filtered:
        conds.append(ent.scope)
    date_f = fields.get(ent.date_field)
    if date_f is not None and (q['date_from'] or q['date_to']):
        dl = look(date_f) + ('__date' if date_f.dt else '')
        if q['date_from']:
            conds.append(Q(**{dl + '__gte': datetime.date.fromisoformat(q['date_from'])}))
        if q['date_to']:
            conds.append(Q(**{dl + '__lte': datetime.date.fromisoformat(q['date_to'])}))
    for fl in q['filters']:
        f = fields[fl['field']]
        conds.append(_filter_q(f, fl, look(f), today))
    group_plan = [(fields[g['field']], g['bucket']) for g in q['group_by']]
    group_looks = [look(f) for f, _b in group_plan]
    agg_plan = [(a['fn'], fields.get(a['field']), a['label']) for a in q['aggregations']]
    agg_looks = [look(f) if f is not None else None for _fn, f, _l in agg_plan]
    col_plan = [fields[c] for c in q['columns']]
    col_looks = [look(f) for f in col_plan]

    qs = ent.base()
    if ann:
        qs = qs.annotate(**ann)
    for c in conds:
        qs = qs.filter(c)

    notes = list(ent.notes) if (ent.scope is not None and not state_filtered) else []
    limit = q['limit']
    labels = [a['label'] for a in q['aggregations']]
    summary = None

    if q['group_by']:
        gx = {}
        for i, ((f, bucket), lk) in enumerate(zip(group_plan, group_looks)):
            gx[f'g{i}'] = _bucket_expr(lk, bucket) if bucket else F(lk)
            if f.ids:
                gx[f'gi{i}'] = F(f.ids)
        aggx = {f'a{j}': _agg_expr(fn, f, lk) for j, ((fn, f, _l), lk) in enumerate(zip(agg_plan, agg_looks))}
        grouped = qs.order_by().annotate(**gx).values(*gx).annotate(**aggx)
        for h in q['having']:
            grouped = grouped.filter(**{f'a{h["agg"]}__{HAVING_OPS[h["op"]]}': h['value']})
        total = grouped.count()
        order = [('-' if s['dir'] == 'desc' else '') + (f'g{s["i"]}' if s['kind'] == 'g' else f'a{s["i"]}') for s in q['sort']]
        order += [k for k in gx]
        data = list(grouped.order_by(*order)[:limit])
        rows = [[_group_cell(f, b, r[f'g{i}']) for i, (f, b) in enumerate(group_plan)]
                + [_agg_cell(fn, f, r[f'a{j}']) for j, (fn, f, _l) in enumerate(agg_plan)] for r in data]
        cols = ([{'key': f'g{i}', 'label': _group_label(f, b), 'kind': 'text', 'pii': f.pii, 'free': _free(f)}
                 for i, (f, b) in enumerate(group_plan)]
                + [{'key': f'a{j}', 'label': lab, 'kind': _agg_kind(fn, f, [r[len(group_plan) + j] for r in rows]), 'pii': ''}
                   for j, (fn, f, lab) in enumerate(agg_plan)])
        if rows and not q['having'] and any(fn in ('count', 'sum') for fn, _f, _l in agg_plan):
            totals = qs.order_by().aggregate(**{f'a{j}': _agg_expr(fn, f, lk) for j, ((fn, f, _l), lk) in enumerate(zip(agg_plan, agg_looks)) if fn in ('count', 'sum')})
            summary = ['الإجمالي'] + [None] * (len(group_plan) - 1) + [
                (_agg_cell(fn, f, totals.get(f'a{j}')) if fn in ('count', 'sum') else None)
                for j, (fn, f, _l) in enumerate(agg_plan)]
    elif q['aggregations']:
        aggx = {f'a{j}': _agg_expr(fn, f, lk) for j, ((fn, f, _l), lk) in enumerate(zip(agg_plan, agg_looks))}
        res = qs.order_by().aggregate(**aggx)
        rows = [[_agg_cell(fn, f, res.get(f'a{j}')) for j, (fn, f, _l) in enumerate(agg_plan)]]
        cols = [{'key': f'a{j}', 'label': lab, 'kind': _agg_kind(fn, f, [rows[0][j]]), 'pii': ''}
                for j, (fn, f, lab) in enumerate(agg_plan)]
        total = 1
    else:
        cx = {f'c{i}': F(lk) for i, lk in enumerate(col_looks)}
        qs = qs.annotate(**cx)
        total = qs.count()
        order = [('-' if s['dir'] == 'desc' else '') + f'c{s["i"]}' for s in q['sort']] + ['pk']
        data = list(qs.order_by(*order).values_list(*cx)[:limit])
        rows = [[_cell(f, v) for f, v in zip(col_plan, r)] for r in data]
        cols = [{'key': f'c{i}', 'label': f.label,
                 'kind': (_kind_of([r[i] for r in rows]) if f.type == 'number' else 'text'), 'pii': f.pii,
                 'free': _free(f)}
                for i, f in enumerate(col_plan)]

    truncated = bool(q['group_by'] or not q['aggregations']) and total > len(rows)
    if truncated:
        notes.append(f'المعروض أول {len(rows)} من {total}')
    title = q['title'] or (ent.label + (' — حسب ' + ' و'.join(_group_label(f, b) for f, b in group_plan) if group_plan else ''))
    return {
        'title': title, 'understood': describe_query(q), 'columns': cols, 'rows': rows, 'summary': summary,
        'row_count': total, 'truncated': truncated,
        'period': [q['date_from'] or '', q['date_to'] or ''], 'notes': notes, 'view': q['view'], 'mode': 'query',
        'aggregated': bool(q['group_by'] or q['aggregations']),
    }


def _free(f):
    """نص حرّ قد يحوي أسماء أو تفاصيل خاصة (سبب الفصل، وصف…): لا يُرسَل للنموذج أبداً."""
    return f.type == 'text' and not f.key.endswith('_name')


def _agg_cell(fn, f, v):
    if v is None:
        return None
    if fn in ('count', 'count_distinct'):
        return int(v)
    if fn in ('min', 'max') and f is not None and f.type == 'date':
        return _as_date(v).isoformat()
    return _num(v)


def _agg_kind(fn, f, values):
    if fn in ('count', 'count_distinct'):
        return 'int'
    if fn in ('min', 'max') and f is not None and f.type == 'date':
        return 'text'
    return _kind_of(values)
