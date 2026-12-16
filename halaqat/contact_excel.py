"""ورقة أرقام التواصل الكاملة: حفظ الأرقام الإضافية وأولوية الإرسال في Excel."""
from collections import defaultdict

from .models import StudentExtraPhone
from .whatsapp_utils import wa_number

SHEET = 'أرقام التواصل'
HEADERS = ('معرّف الطالب', 'اسم الطالب', 'الحلقة', 'مفتاح الرقم', 'الرقم', 'صفة الرقم', 'الأولوية')
LEGACY = {'primary', 'alt1', 'alt2'}


def write_contacts_sheet(workbook, students):
    ws = workbook.create_sheet(SHEET)
    ws.sheet_view.rightToLeft = True
    ws.append(HEADERS)
    ws.freeze_panes = 'A2'
    for col, width in zip('ABCDEFG', (16, 30, 25, 18, 22, 25, 12)):
        ws.column_dimensions[col].width = width
    for student in students:
        for entry in student.phone_entries():
            ws.append([student.pk, student.name, student.circle.name if student.circle_id else '',
                       entry['key'], entry['number'], entry['label'], entry['order']])
    return ws


def import_contacts_sheet(workbook, resolve_student, *, update_extras):
    """إعادة أرقام وأولويات الورقة دون حذف أرقام غائبة منها.

    resolve_student(source_id, name, circle) يضمن الصلاحيات والمطابقة. الخانات
    القديمة تُقرأ أرقامها من ورقة الطلاب الأساسية فقط؛ هذه الورقة تحدد أولويتها.
    update_extras=True لتحديث الإضافات في صفحة الأرقام، وFalse لدمج النسخة الاحتياطية
    دون استبدال بيانات موجودة. الاستدعاء محاط بمعاملة قاعدة بيانات من المستدعي.
    """
    if SHEET not in workbook.sheetnames:
        return set()
    ws = workbook[SHEET]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, ())
    if tuple(header[:len(HEADERS)]) != HEADERS:
        raise ValueError('عناوين ورقة أرقام التواصل غير صحيحة؛ استعمل ملف التصدير.')
    grouped = defaultdict(list)
    for line, row in enumerate(rows, 2):
        row = tuple(row) + (None,) * max(0, len(HEADERS) - len(row))
        if not any(v is not None and str(v).strip() for v in row):
            continue
        sid, name, circle, key, number, label, position = row[:7]
        try:
            raw_sid = sid
            sid = int(sid)
            priority = int(position)
            if sid < 1 or str(raw_sid).strip() not in (str(sid), f'{sid}.0') or priority < 1 or str(position).strip() not in (str(priority), f'{priority}.0'):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f'ورقة أرقام التواصل: معرّف الطالب أو الأولوية غير صالح في السطر {line}.')
        student = resolve_student(sid, str(name or '').strip(), str(circle or '').strip())
        if student is False:          # خارج نطاق هذا الاستيراد عمداً
            continue
        if student is None:
            raise ValueError(f'ورقة أرقام التواصل: تعذّرت مطابقة الطالب في السطر {line}.')
        number, label, key = str(number or '').strip(), str(label or '').strip(), str(key or '').strip()
        if not number or len(number) > 20 or len(label) > 40:
            raise ValueError(f'ورقة أرقام التواصل: رقم أو صفة غير صالحة في السطر {line}.')
        grouped[student.pk].append((student, key, number, label, priority, line))

    changed = set()
    for items in grouped.values():
        student = items[0][0]
        if len({item[4] for item in items}) != len(items):
            raise ValueError(f'أولويات مكرّرة للطالب {student.name} في ورقة أرقام التواصل.')
        ordered_keys = []
        for _, key, number, label, priority, line in sorted(items, key=lambda x: x[4]):
            if key in LEGACY:
                # لا تعكس نسخة الأعمدة القديمة التعديلات التي جرت عليها في الورقة الأساسية.
                if key not in {e['key'] for e in student.phone_entries()}:
                    continue
                mapped_key = key
            else:
                if not wa_number(number):
                    raise ValueError(f'رقم واتساب غير صالح في السطر {line}.')
                extra = None
                if key:
                    if not key.startswith('extra:') or not key[6:].isdigit():
                        raise ValueError(f'مفتاح رقم غير صالح في السطر {line}.')
                    if update_extras:
                        extra = StudentExtraPhone.objects.filter(student=student, pk=int(key[6:])).first()
                        if extra is None:
                            raise ValueError(f'الرقم الإضافي لا يخص هذا الطالب في السطر {line}.')
                if extra is None:
                    # استعادة إلى قاعدة مختلفة أو تكرار الاستيراد دون إنشاء نسخ مكرّرة.
                    matches = list(StudentExtraPhone.objects.filter(student=student, number=number, label=label)[:2])
                    if len(matches) > 1:
                        raise ValueError(f'رقم إضافي مكرر للطالب {student.name}.')
                    extra = matches[0] if matches else StudentExtraPhone.objects.create(
                        student=student, number=number, label=label)
                    if not matches:
                        changed.add(student.pk)
                elif update_extras and (extra.number != number or extra.label != label):
                    extra.number, extra.label = number, label
                    extra.save(update_fields=['number', 'label'])
                    changed.add(student.pk)
                mapped_key = f'extra:{extra.pk}'
            if mapped_key in ordered_keys:
                raise ValueError(f'رقم مكرر للطالب {student.name} في ورقة أرقام التواصل.')
            ordered_keys.append(mapped_key)
        current = [e['key'] for e in student.phone_entries()]
        combined = ordered_keys + [key for key in current if key not in ordered_keys]
        # الدمج لا يغيّر ترتيباً محفوظاً مسبقاً، والاستبدال يستعيده من الملف.
        if (update_extras or not student.phone_order) and combined != current:
            student.phone_order = combined
            student.save(update_fields=['phone_order', 'updated_at'])
            changed.add(student.pk)
    return changed
