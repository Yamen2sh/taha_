"""
عمليات أرقام الطالب (إضافة / حذف / تعديل / تغيير الأولوية) بخطوتين: معاينة موقَّعة ثم تأكيد.

المنطق مطابق لصفحة الموقع `views.student_contacts` (نفس الملح `student-contact-change`، ونفس فحوص
التغيّر والتكرار)، ويُستعمل من واجهة التطبيق `/api/app/v1/students/{id}/phones/…`.
"""
import secrets

from django.core import signing
from django.core.cache import cache
from django.db import transaction

from .models import PHONE_RELATION_ERROR, Student, StudentExtraPhone, relation_allowed
from .telegram_utils import queue_telegram_line
from .whatsapp_utils import wa_number

SALT = 'student-contact-change'
MAX_AGE = 1800                                   # نصف ساعة، كما في الموقع
_LEGACY = {'primary': ('phone', 'phone_label'),
           'alt1': ('phone_alt1', 'phone_alt1_label'),
           'alt2': ('phone_alt2', 'phone_alt2_label')}


class ContactConflict(ValueError):
    """تغيّرت الأرقام منذ المعاينة، أو سبق تأكيد العملية (يقابل HTTP 409)."""


def _label(entry):
    return entry['label'] or 'الصفة غير محددة'


def _clean_number_and_label(params, entries, ignore_key=None, current_label=''):
    number = str(params.get('number') or '').strip()
    label = str(params.get('label') or '').strip()
    if len(number) > 20 or len(label) > 40 or not wa_number(number):
        raise ValueError('أدخل رقماً صحيحاً وصفة لا تزيد عن 40 حرفاً.')
    if not relation_allowed(label, current_label):
        raise ValueError(PHONE_RELATION_ERROR)
    if any(e['key'] != ignore_key and wa_number(e['number']) == wa_number(number) for e in entries):
        raise ValueError('هذا الرقم موجود لهذا الطالب بالفعل.')
    return number, label


def _priority(params, default=None):
    raw = params.get('priority')
    if raw in (None, ''):
        if default is None:
            raise ValueError('أولوية الرقم مطلوبة.')
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError('أولوية الرقم يجب أن تكون عدداً صحيحاً.')


def build_preview(student, user_pk, params):
    """
    يتحقق من الطلب ولا يحفظ شيئاً. يعيد (token, وصف العملية, الأرقام الحالية).
    `params`: action (add|edit|delete|move) + number/label/priority/key حسب العملية.
    """
    action = str(params.get('action') or '')
    entries = student.phone_entries()
    entry_map = {e['key']: e for e in entries}
    data = {'student': student.pk, 'user': user_pk, 'action': action,
            'entries': entries, 'nonce': secrets.token_hex(24)}
    if action == 'add':
        number, label = _clean_number_and_label(params, entries)
        priority = _priority(params, len(entries) + 1)
        if not 1 <= priority <= len(entries) + 1:
            raise ValueError('أولوية الرقم خارج النطاق.')
        data.update(number=number, label=label, priority=priority)
        description = f'إضافة الرقم {number} ({label or "الصفة غير محددة"}) بالأولوية {priority}'
    elif action in ('delete', 'edit', 'move'):
        key = str(params.get('key') or '')
        if key not in entry_map:
            raise ValueError('الرقم غير موجود أو تغيّر؛ حدّث القائمة.')
        data['key'] = key
        entry = entry_map[key]
        if action == 'delete':
            description = f'حذف الرقم {entry["number"]} ({_label(entry)})'
        elif action == 'edit':
            number, label = _clean_number_and_label(params, entries, ignore_key=key,
                                                    current_label=entry['label'])
            data.update(number=number, label=label)
            description = (f'تعديل {entry["number"]} ({_label(entry)}) '
                           f'إلى {number} ({label or "الصفة غير محددة"})')
        else:
            priority = _priority(params)
            if not 1 <= priority <= len(entries):
                raise ValueError('أولوية الرقم خارج النطاق.')
            data['priority'] = priority
            description = f'تغيير أولوية الرقم {entry["number"]} إلى {priority}'
    else:
        raise ValueError('عملية غير معروفة (add | edit | delete | move).')
    return signing.dumps(data, salt=SALT, compress=True), description, entries


def apply_confirmed(token, user_pk, student_pk, may_edit):
    """
    ينفّذ عملية سبقت معاينتها. `may_edit(student)` ⇒ هل ما زال للمستخدم حق التعديل.
    يعيد (الطالب بعد الحفظ، وصف العملية). يرفع ValueError أو ContactConflict.
    """
    try:
        data = signing.loads(token or '', salt=SALT, max_age=MAX_AGE)
        if data['student'] != student_pk or data['user'] != user_pk:
            raise ValueError('التأكيد غير صالح.')
    except (signing.BadSignature, KeyError, TypeError):
        raise ValueError('انتهت المعاينة أو الرمز غير صالح؛ أعد المعاينة.')

    with transaction.atomic():
        try:
            student = Student.objects.select_for_update().get(pk=student_pk)
        except Student.DoesNotExist:
            raise ValueError('الطالب غير موجود.')
        if not may_edit(student):
            raise ValueError('لم تعد تملك صلاحية تعديل أرقام الطالب.')
        entries = student.phone_entries()
        if entries != data['entries']:
            raise ContactConflict('تغيّرت الأرقام منذ المعاينة؛ أعد العملية.')
        if not cache.add('contact-change:' + data['nonce'], 'used', timeout=MAX_AGE):
            raise ContactConflict('سبق تأكيد هذه العملية.')

        keys = [e['key'] for e in entries]
        action = data['action']
        changed_fields = []
        if action == 'add':
            extra = StudentExtraPhone.objects.create(student=student, number=data['number'], label=data['label'])
            keys.insert(data['priority'] - 1, f'extra:{extra.pk}')
            detail = f'إضافة {extra.number} ({extra.label or "الصفة غير محددة"}) بأولوية {data["priority"]}'
        elif action == 'delete':
            key = data['key']
            entry = next(e for e in entries if e['key'] == key)
            keys.remove(key)
            if key.startswith('extra:'):
                deleted, _ = StudentExtraPhone.objects.filter(student=student, pk=int(key[6:])).delete()
                if not deleted:
                    raise _missing()
            else:
                number_field, label_field = _LEGACY[key]
                setattr(student, number_field, '')
                setattr(student, label_field, '')
                changed_fields = [number_field, label_field]
            detail = f'حذف {entry["number"]} ({_label(entry)})'
        elif action == 'edit':
            key = data['key']
            entry = next(e for e in entries if e['key'] == key)
            if key.startswith('extra:'):
                updated = StudentExtraPhone.objects.filter(student=student, pk=int(key[6:])).update(
                    number=data['number'], label=data['label'])
                if not updated:
                    raise _missing()
            else:
                number_field, label_field = _LEGACY[key]
                setattr(student, number_field, data['number'])
                setattr(student, label_field, data['label'])
                changed_fields = [number_field, label_field]
            detail = (f'تعديل {entry["number"]} ({_label(entry)}) '
                      f'إلى {data["number"]} ({data["label"] or "الصفة غير محددة"})')
        elif action == 'move':
            key = data['key']
            entry = next(e for e in entries if e['key'] == key)
            keys.remove(key)
            keys.insert(data['priority'] - 1, key)
            detail = f'تغيير أولوية {entry["number"]} إلى {data["priority"]}'
        else:
            raise ValueError('عملية غير معروفة.')

        student.phone_order = keys
        student.save(update_fields=changed_fields + ['phone_order', 'updated_at'])
        return student, detail


def _missing():
    return ContactConflict('الرقم لم يعد موجوداً.')


def notify(student, detail, who):
    """سطر تلغرام مجمَّع كما في الموقع (يُرسل بعد نجاح الحفظ)."""
    name = student.name
    transaction.on_commit(lambda: queue_telegram_line(f'📞 {name}: {detail}', who=who))
