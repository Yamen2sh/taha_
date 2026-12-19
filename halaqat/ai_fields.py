"""
سجلّ حقول المساعد الإحصائي: مصدر واحد لكل ما يمكن الفلترة به.

لماذا هذا الملف؟
  المساعد يحوّل السؤال إلى «مواصفة» ثم ينفّذها الكود. وحتى يشمل أي معلومة عن الطالب أو الحلقة أو
  الأستاذ دون تعديل البرومت ولا الواجهة في كل مرة، يُبنى كل شيء من هذا السجل:
    • البرومت (فهرس الحقول)               ← catalog_text()
    • أداة النموذج (قائمة الحقول المسموحة)  ← field_keys() / OPS
    • التحقق من المواصفة                    ← validate_filters()
    • التنفيذ                               ← apply_filters()
    • واجهة «البناء اليدوي»                  ← ui_fields()

كيف تُضاف معلومة جديدة؟
  1) حقل جديد (نصي/رقمي/تاريخ/نعم-لا/خيارات) في نموذج Student أو Teacher أو Circle:
     **لا تفعل شيئاً** — يُكتشف تلقائياً بعنوانه (verbose_name) ويظهر في البرومت والواجهة.
     (لتجاهل حقل بعينه أضفه إلى _SKIP.)
  2) معلومة محسوبة (مثل العمر): أضف سطراً في _student_virtuals() أو _teacher_virtuals()
     وحقل قيمتها في _load_student_attrs().

الخصوصية: أرقام الهواتف وروابط المجموعات لا تُفلتر بمحتواها أبداً، بل بوجودها فقط (has_*).
"""
import datetime
import math
import re
from dataclasses import dataclass, field as dc_field
from typing import Any

from django.db import models

# ───────────────────────── العمليات ─────────────────────────

# المفتاح ⇒ الاسم العربي العام (قد يُستبدل باسم أدق حسب نوع الحقل، انظر OP_LABELS)
OPS = {
    'contains': 'يحتوي', 'not_contains': 'لا يحتوي',
    'eq': 'يساوي', 'ne': 'لا يساوي',
    'gt': 'أكبر من', 'gte': 'لا يقل عن', 'lt': 'أصغر من', 'lte': 'لا يزيد عن',
    'empty': 'فارغ / غير محدد', 'not_empty': 'له قيمة',
    'is_true': 'نعم', 'is_false': 'لا',
}
OPS_BY_TYPE = {
    'text':   ('contains', 'not_contains', 'eq', 'ne', 'empty', 'not_empty'),
    'number': ('eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'empty', 'not_empty'),
    'date':   ('eq', 'gt', 'gte', 'lt', 'lte', 'empty', 'not_empty'),
    'bool':   ('is_true', 'is_false'),
    'choice': ('eq', 'ne'),
}
OP_LABELS = {   # أسماء أدق للتواريخ
    'date': {'eq': 'في يوم', 'gt': 'بعد', 'gte': 'في أو بعد', 'lt': 'قبل', 'lte': 'في أو قبل'},
}
TYPE_LABELS = {'text': 'نص', 'number': 'رقم', 'date': 'تاريخ YYYY-MM-DD', 'bool': 'نعم/لا', 'choice': 'اختيار'}
MAX_FILTERS = 8


def op_label(ftype, op):
    return OP_LABELS.get(ftype, {}).get(op) or OPS.get(op, op)


# ───────────────────────── تعريف الحقل ─────────────────────────

@dataclass
class Field:
    key: str
    label: str
    type: str                     # text | number | date | bool | choice
    subject: str                  # students | teachers
    source: str = 'virtual'       # column (عمود في ORM) | virtual (يُحسب في _load_*_attrs)
    path: str = ''                # مسار ORM للأعمدة، مثل circle__teacher__name
    choices: list = dc_field(default_factory=list)      # [(القيمة، الاسم)] لنوع choice
    hint: str = ''

    @property
    def ops(self):
        return OPS_BY_TYPE[self.type]


# حقول لا تدخل الفهرس التلقائي: معرّفات وبيانات نظامية وحساسة (تُغطّى بحقول has_* أو بحقول مُنسَّقة أدناه)
_SKIP = {
    'id', 'updated_at', 'created_at', 'phone', 'phone_alt1', 'phone_alt2', 'phone_label', 'phone_alt1_label',
    'phone_alt2_label', 'phone_order', 'circle', 'parked_at', 'waiting_since', 'withdrawn_at',
    'teacher', 'substitute_teacher', 'substitute_date', 'whatsapp_group_invite', 'birth_date', 'joined_at',
    'display_order',
}

_SIMPLE_TYPES = (
    ((models.CharField, models.TextField), 'text'),         # URLField وEmailField يرثان من CharField
    ((models.BooleanField,), 'bool'),
    ((models.IntegerField, models.FloatField, models.DecimalField), 'number'),
    ((models.DateTimeField, models.DateField), 'date'),     # DateTimeField يرث من DateField
)


def _simple_type(f):
    if getattr(f, 'choices', None):
        return 'choice'
    for classes, name in _SIMPLE_TYPES:
        if isinstance(f, classes):
            return name
    return None


def _auto_fields(model, subject, prefix='', path_prefix=''):
    """حقول النموذج البسيطة تُكتشف تلقائياً (اسم الحقل ⇒ مفتاح، verbose_name ⇒ العنوان)."""
    out = []
    for f in model._meta.get_fields():
        if not getattr(f, 'concrete', False) or f.many_to_many or f.name in _SKIP or f.is_relation:
            continue
        ftype = _simple_type(f)
        if ftype is None:
            continue
        label = str(getattr(f, 'verbose_name', f.name))
        choices = [(str(v), str(n)) for v, n in f.choices] if ftype == 'choice' else []
        out.append(Field(prefix + f.name, (('الحلقة: ' if prefix == 'circle_' else '') + label), ftype, subject,
                         'column', path_prefix + f.name, choices))
    return out


def _student_virtuals():
    return [
        Field('name', 'اسم الطالب', 'text', 'students', 'column', 'name'),
        Field('age', 'العمر (بالسنوات)', 'number', 'students', hint='من سنة الميلاد'),
        Field('birth_year', 'سنة الميلاد', 'number', 'students'),
        Field('circle_name', 'اسم الحلقة', 'text', 'students', 'column', 'circle__name'),
        Field('teacher_name', 'اسم أستاذ الحلقة', 'text', 'students', 'column', 'circle__teacher__name'),
        Field('has_phone', 'له رقم هاتف مسجَّل', 'bool', 'students'),
        Field('has_extra_phone', 'له رقم هاتف احتياطي', 'bool', 'students'),
        Field('joined_at', 'تاريخ الانضمام', 'date', 'students', 'column', 'joined_at'),
        Field('withdrawn_at', 'تاريخ الفصل (فارغ = غير مفصول)', 'date', 'students', 'column', 'withdrawn_at'),
        Field('is_withdrawn', 'مفصول', 'bool', 'students'),
        Field('in_waiting', 'في قائمة الانتظار', 'bool', 'students'),
        Field('is_parked', 'في الحاوية المؤقتة', 'bool', 'students'),
        Field('last_page', 'آخر صفحة مسمَّعة', 'number', 'students', hint='رقم صفحة المصحف'),
        Field('last_recited_on', 'تاريخ آخر تسميع', 'date', 'students'),
        Field('circle_has_whatsapp', 'حلقته لها مجموعة واتساب', 'bool', 'students'),
        Field('circle_order', 'ترتيب حلقته في العرض', 'number', 'students', 'column', 'circle__display_order'),
    ]


def _teacher_virtuals():
    return [
        Field('name', 'اسم الأستاذ', 'text', 'teachers', 'column', 'name'),
        Field('has_phone', 'له رقم هاتف مسجَّل', 'bool', 'teachers'),
        Field('circle_count', 'عدد حلقاته', 'number', 'teachers'),
        Field('circle_names', 'أسماء حلقاته', 'text', 'teachers'),
        Field('student_count', 'عدد طلاب حلقاته', 'number', 'teachers'),
    ]


def registry(subject):
    """كل حقول الفلترة المتاحة لفئة (students|teachers): المُنسَّقة أولاً ثم المكتشفة تلقائياً."""
    from .models import Circle, Student, Teacher
    if subject == 'teachers':
        fields = _teacher_virtuals() + _auto_fields(Teacher, 'teachers')
    else:
        fields = (_student_virtuals() + _auto_fields(Student, 'students')
                  + _auto_fields(Circle, 'students', prefix='circle_', path_prefix='circle__'))
    seen, out = set(), []
    for f in fields:
        if f.key not in seen:
            seen.add(f.key)
            out.append(f)
    return out


def get_field(subject, key):
    return next((f for f in registry(subject) if f.key == key), None)


def field_keys():
    """كل المفاتيح الممكنة (للأداة): اتحاد الفئتين."""
    keys = []
    for s in ('students', 'teachers'):
        for f in registry(s):
            if f.key not in keys:
                keys.append(f.key)
    return keys


# ───────────────────────── للبرومت والواجهة ─────────────────────────

def catalog_text():
    """فهرس الحقول بصيغة نصية للبرومت — يتجدد تلقائياً مع أي حقل جديد."""
    lines = []
    for subject, title in (('students', 'حقول الطلاب (subject=students)'), ('teachers', 'حقول الأساتذة (subject=teachers)')):
        lines.append(f'{title}:')
        for f in registry(subject):
            ops = '، '.join(f'{o}' for o in f.ops)
            extra = ''
            if f.type == 'choice' and f.choices:
                extra = ' — القيم: ' + '، '.join(f'{v}={n}' for v, n in f.choices)
            if f.hint:
                extra += f' — {f.hint}'
            lines.append(f'  • {f.key}: {f.label} [{TYPE_LABELS[f.type]}] العمليات: {ops}{extra}')
    return '\n'.join(lines)


def ui_fields():
    """للواجهة: {subject: [{key, label, type, ops:[{key,label}], choices}]}."""
    return {s: [{'key': f.key, 'label': f.label, 'type': f.type,
                 'ops': [{'key': o, 'label': op_label(f.type, o)} for o in f.ops],
                 'choices': [{'value': v, 'label': n} for v, n in f.choices]}
                for f in registry(s)] for s in ('students', 'teachers')}


# ───────────────────────── التحقق من الفلاتر ─────────────────────────

def _norm(s):
    from .ai_query import norm_ar
    return norm_ar(s)


def _parse_date(v):
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    if isinstance(v, str):
        try:
            return datetime.date.fromisoformat(v.strip()[:10])
        except ValueError:
            return None
    return None


def validate_filters(raw, subject):
    """ينظّف فلاتر النموذج/الواجهة. يعيد (filters، تحذيرات). لا يثق بأي شيء من الخارج."""
    warns, out = [], []
    items = raw if isinstance(raw, (list, tuple)) else []
    for item in items:
        if len(out) >= MAX_FILTERS:
            warns.append(f'تم الاكتفاء بأول {MAX_FILTERS} فلاتر')
            break
        if not isinstance(item, dict):
            continue
        key, op, value = item.get('field'), item.get('op'), item.get('value')
        f = get_field(subject, key) if isinstance(key, str) else None
        if f is None:
            warns.append(f'تم تجاهل فلتر على حقل غير مدعوم: {str(key)[:30]}')
            continue
        if op not in f.ops:
            warns.append(f'العملية «{str(op)[:20]}» لا تصلح لحقل «{f.label}» فتم تجاهل الفلتر')
            continue
        if op in ('empty', 'not_empty', 'is_true', 'is_false'):
            out.append({'field': f.key, 'op': op, 'value': None})
            continue
        if f.type == 'text':
            v = str(value or '').strip()[:80] if isinstance(value, (str, int, float)) else ''
            if not v:
                warns.append(f'فلتر «{f.label}» بلا قيمة فتم تجاهله')
                continue
        elif f.type == 'number':
            try:
                v = float(str(value).strip().replace(',', '.')) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None
            except ValueError:
                v = None
            if v is None or not math.isfinite(v) or abs(v) > 1e9:
                warns.append(f'قيمة «{f.label}» ليست رقماً صالحاً فتم تجاهل الفلتر')
                continue
            v = int(v) if v == int(v) else v
        elif f.type == 'date':
            d = _parse_date(value)
            if d is None:
                warns.append(f'تاريخ «{f.label}» غير صالح فتم تجاهل الفلتر')
                continue
            v = d.isoformat()
        else:   # choice
            allowed = {c[0] for c in f.choices}
            v = str(value or '').strip()
            if v not in allowed:
                warns.append(f'قيمة «{f.label}» غير معروفة فتم تجاهل الفلتر')
                continue
        out.append({'field': f.key, 'op': op, 'value': v})
    return out, warns


def describe_filter(subject, flt):
    f = get_field(subject, flt['field'])
    if f is None:
        return ''
    label = op_label(f.type, flt['op'])
    if flt['op'] in ('empty', 'not_empty'):
        return f'{f.label}: {label}'
    if flt['op'] in ('is_true', 'is_false'):
        return f'{f.label}: {label}'
    val = dict(f.choices).get(flt['value'], flt['value']) if f.type == 'choice' else flt['value']
    return f'{f.label} {label} {val}'


# ───────────────────────── التنفيذ ─────────────────────────

def _load_student_attrs(ids, needed, today):
    """{student_id: {key: value}} للحقول المطلوبة فقط — استعلام واحد (+ الكاش لآخر تسميع)."""
    from . import cache_utils
    from .models import Student, age_from_birth_date
    attrs = {i: {} for i in ids}
    cols = {'id', 'birth_date', 'phone', 'phone_alt1', 'phone_alt2', 'parked_at', 'waiting_since',
            'withdrawn_at', 'circle__whatsapp_group_invite', 'circle_id'}
    col_fields = [f for f in registry('students') if f.key in needed and f.source == 'column']
    cols.update(f.path for f in col_fields)
    rows = Student.objects.filter(id__in=list(ids)).select_related('circle', 'circle__teacher').values(*cols)
    for r in rows:
        a = attrs[r['id']]
        bd = r['birth_date']
        a['age'] = age_from_birth_date(bd, today) if bd else None
        a['birth_year'] = bd.year if bd else None
        a['has_phone'] = bool(r['phone'] or r['phone_alt1'] or r['phone_alt2'])
        a['has_extra_phone'] = bool(r['phone_alt1'] or r['phone_alt2'])
        a['is_withdrawn'] = r['withdrawn_at'] is not None
        a['in_waiting'] = r['waiting_since'] is not None
        a['is_parked'] = r['parked_at'] is not None
        a['circle_has_whatsapp'] = bool(r['circle__whatsapp_group_invite'])
        for f in col_fields:
            a[f.key] = r[f.path]
    if needed & {'last_page', 'last_recited_on'}:
        for sid, _n, _cid, _cn, page, _b, last_on in cache_utils.students_search_rows():
            if sid in attrs:
                attrs[sid]['last_page'] = page
                attrs[sid]['last_recited_on'] = last_on
    return attrs


def _load_teacher_attrs(ids, needed):
    from django.db.models import Count, Q
    from .models import Teacher
    attrs = {i: {} for i in ids}
    qs = (Teacher.objects.filter(id__in=list(ids))
          .annotate(_cc=Count('circles', distinct=True),
                    _sc=Count('circles__students', distinct=True,
                              filter=Q(circles__students__withdrawn_at__isnull=True,
                                       circles__students__parked_at__isnull=True))))
    names = {}
    if 'circle_names' in needed:
        from .models import Circle
        for tid, name in Circle.objects.filter(teacher_id__in=list(ids)).values_list('teacher_id', 'name'):
            names.setdefault(tid, []).append(name)
    col_fields = [f for f in registry('teachers') if f.key in needed and f.source == 'column']
    for t in qs:
        a = attrs[t.id]
        a['has_phone'] = bool(t.phone)
        a['circle_count'] = t._cc
        a['student_count'] = t._sc
        a['circle_names'] = '، '.join(names.get(t.id, []))
        for f in col_fields:
            a[f.key] = getattr(t, f.path, None)
    return attrs


def _match(f, op, value, actual):
    if op in ('is_true', 'is_false'):
        return bool(actual) == (op == 'is_true')
    empty = actual is None or actual == ''
    if op == 'empty':
        return empty
    if op == 'not_empty':
        return not empty
    if empty:
        return op in ('ne', 'not_contains')          # «لا يساوي/لا يحتوي» يُطابق غير المحدَّد
    if f.type == 'text':
        a, v = _norm(actual), _norm(value)
        return {'contains': v in a, 'not_contains': v not in a, 'eq': a == v, 'ne': a != v}[op]
    if f.type == 'choice':
        return (str(actual) == value) if op == 'eq' else (str(actual) != value)
    if f.type == 'date':
        a, v = _parse_date(actual), _parse_date(value)
        if a is None or v is None:
            return False
    else:
        try:
            a, v = float(actual), float(value)
        except (TypeError, ValueError):
            return False
    return {'eq': a == v, 'ne': a != v, 'gt': a > v, 'gte': a >= v, 'lt': a < v, 'lte': a <= v}[op]


def apply_filters(people, filters, subject, today):
    """يُبقي من people (قوائم قواميس فيها id) من يحقق **كل** الفلاتر. يعيد (people، ملاحظات)."""
    if not filters or not people:
        return people, []
    needed = {f['field'] for f in filters}
    ids = [p['id'] for p in people]
    attrs = (_load_student_attrs(ids, needed, today) if subject == 'students'
             else _load_teacher_attrs(ids, needed))
    checks = []
    for flt in filters:
        f = get_field(subject, flt['field'])
        if f is not None:
            checks.append((f, flt['op'], flt['value']))
    kept = [p for p in people
            if all(_match(f, op, val, attrs.get(p['id'], {}).get(f.key)) for f, op, val in checks)]
    return kept, []
