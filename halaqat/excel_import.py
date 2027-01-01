"""
استيراد ملف Excel صادر مسبقاً عن النظام (ملف «إرسال البيانات إلى تلغرام» أو «تنزيل نسخة Excel»).

وضعان:
  - merge   (دمج): يضيف ما ليس موجوداً فقط، ولا يحذف أو يكتب فوق أي سجل حالي
                   (يُكمِل فقط الحقول الفارغة لدى السجلات الموجودة: الهاتف، الملاحظات، تاريخ الميلاد…).
  - replace (استبدال): يمسح كل البيانات ثم يستورد الملف كاملاً.

المطابقة:
  - الملفات الحديثة تحوي أعمدة «المعرّف» في آخر كل ورقة ⇒ مطابقة دقيقة حتى مع تكرار الأسماء
    (حلقتان بنفس الاسم، طالب انتقل بين حلقات…).
  - الملفات القديمة (بدون معرّفات) تُطابَق بالأسماء: الأستاذ/الحلقة/الدورة بالاسم، والطالب بـ (الاسم + الحلقة).

أوراق الملف (بنفس أسماء التصدير؛ الأعمدة بعد «…» اختيارية):
  الأساتذة:      م | اسم الأستاذ | رقم الهاتف | المعرّف
  الحلقات:       م | اسم الحلقة | الأستاذ | عدد الطلاب | الوصف | ترتيب العرض | المعرّف | معرّف الأستاذ
  الطلاب:        المعرّف | اسم الطالب | الحلقة | الرقم الأساسي | رقم احتياطي ١ | رقم احتياطي ٢ |
                 ملاحظات | صفة الرقم الأساسي | صفة احتياطي ١ | صفة احتياطي ٢
                 (وتُقبل أيضاً ورقة التصدير القديمة بترتيب م/الهاتف/تاريخ الانضمام)
  حضور الحلقات:  التاريخ | الحلقة | النوع | الاسم | الحالة | معرّف الشخص | معرّف الحلقة
  الدورات:       م | اسم الدورة | الأساتذة | عدد الطلاب | الوصف | المعرّف | معرّفات الأساتذة | معرّفات الطلاب
  حضور الدورات:  التاريخ | الدورة | النوع | الاسم | الحالة | معرّف الشخص | معرّف الدورة
  التفقد العام:  التاريخ | اسم الأستاذ | الحالة | معرّف الأستاذ
  السبر:         التاريخ | اسم الطالب | الحلقة | التفاصيل | معرّف الطالب
  التسميع:       التاريخ | اسم الطالب | الحلقة | النوع | من سورة | من آية | إلى سورة | إلى آية | التقدير | ملاحظات
                 | معرّف الطالب | معرّف الحلقة | رقم سورة البداية | رقم سورة النهاية
"""
import datetime

from django.db import connection, transaction

from . import account_links, quran
from .models import (
    Teacher, Circle, Student, Attendance, TeacherAttendance,
    Course, CourseAttendance, CourseTeacherAttendance, TeacherDailyAttendance, Sabr, Recitation, StudentNote,
)

_STATUS_MAP = {display: value for value, display in Attendance.STATUS_CHOICES}


def _status(arabic):
    v = str(arabic or '').strip()
    return _STATUS_MAP.get(v, v if v in dict(Attendance.STATUS_CHOICES) else 'present')


def _clean(val):
    s = str(val).strip() if val is not None else ''
    return '' if s in ('—', 'None', '') else s


LABEL_MAX = 40          # طول "صفة الرقم" في models.Student

# خرائط أسماء الأعمدة ← مواضعها. تُقرأ من صف العناوين إن وُجد، وإلا تُستنتج من الشكل.
_STUDENT_HEADER_ALIASES = {
    'xid': ('المعرّف', 'معرف', 'id'),
    'name': ('اسم الطالب', 'الاسم', 'اسم'),
    'circle': ('الحلقة', 'حلقة'),
    'phone': ('الرقم الأساسي', 'رقم الهاتف', 'الهاتف', 'الرقم'),
    'phone_label': ('صفة الرقم الأساسي', 'صفة الرقم', 'صفة الأساسي'),
    'phone_alt1': ('رقم احتياطي ١', 'رقم احتياطي 1', 'احتياطي ١', 'احتياطي 1'),
    'phone_alt1_label': ('صفة احتياطي ١', 'صفة احتياطي 1', 'صفة الرقم الاحتياطي ١'),
    'phone_alt2': ('رقم احتياطي ٢', 'رقم احتياطي 2', 'احتياطي ٢', 'احتياطي 2'),
    'phone_alt2_label': ('صفة احتياطي ٢', 'صفة احتياطي 2', 'صفة الرقم الاحتياطي ٢'),
    'notes': ('ملاحظات', 'ملاحظة'),
    'joined': ('تاريخ الانضمام', 'الانضمام'),
    'birth': ('تاريخ الميلاد', 'سنة الميلاد', 'الميلاد'),
    'circle_xid': ('معرّف الحلقة',),
    'state': ('الحالة',),
    'withdrawn_at': ('تاريخ الفصل',),
    'withdrawn_reason': ('سبب الفصل',),
    'waiting_since': ('في الانتظار منذ',),
    'parked_at': ('في الحاوية منذ',),
}

# الشكل الاحتياطي حين لا تكون العناوين معروفة (لا يخسر أعمدة).
_STUDENT_DEFAULT_COLUMNS = {
    'name': 1, 'circle': 2, 'phone': 3,
    'phone_alt1': 4, 'phone_alt2': 5, 'notes': 6,
    'phone_label': 7, 'phone_alt1_label': 8, 'phone_alt2_label': 9,
    'xid': 0, 'circle_xid': None, 'joined': None, 'birth': None,
    'state': None, 'withdrawn_at': None, 'withdrawn_reason': None,
    'waiting_since': None, 'parked_at': None,
}


def _norm_header(value):
    """يطبّع عنوان العمود: بلا مسافات زائدة، وبالأرقام العربية موحَّدة."""
    text = str(value or '').strip()
    for ar, en in (('١', '1'), ('٢', '2'), ('٣', '3'), ('٤', '4')):
        text = text.replace(ar, en)
    return ' '.join(text.split())


def student_columns_from_header(header):
    """مواضع أعمدة الطلاب من العناوين، أو None إن لم يُعرف الاسم والرقم الأساسي."""
    found = {}
    for index, cell in enumerate(header or ()):
        text = _norm_header(cell)
        for key, aliases in _STUDENT_HEADER_ALIASES.items():
            if key not in found and any(text == _norm_header(a) for a in aliases):
                found[key] = index
                break
    if 'name' not in found or 'phone' not in found:
        return None
    cols = {key: None for key in _STUDENT_DEFAULT_COLUMNS}
    cols.update(found)
    return cols


def _student_columns(wb):
    """يقرأ أسماء أعمدة ورقة الطلاب ويدعم العناوين القديمة دون تخمين مواضعها."""
    if 'الطلاب' not in wb.sheetnames:
        return dict(_STUDENT_DEFAULT_COLUMNS)
    header = next(wb['الطلاب'].iter_rows(min_row=1, max_row=1, values_only=True), ())
    cols = student_columns_from_header(header)
    if cols is None:
        raise ValueError("ورقة الطلاب يجب أن تحتوي على عنوانَي اسم الطالب ورقم الهاتف.")
    return cols


# حدود الأطوال تطابق max_length في models.py. PostgreSQL يرفض ما يزيد عنها بينما SQLite يتسامح،
# لذلك نقتطع عند القراءة (للإنشاء ولمفاتيح المطابقة معاً) كي لا تُفشل خلية واحدة الاستيراد كله.
NAME_MAX, PHONE_MAX, TEXT_MAX = 150, 20, 255


def _name(val):
    return _clean(val)[:NAME_MAX]


def _cell(row, i):
    if i is None:                      # عمود غير موجود في هذه الورقة
        return None
    return row[i] if row is not None and len(row) > i else None


def _xid(row, i):
    """معرّف التصدير (رقم صحيح) أو None."""
    v = _cell(row, i)
    try:
        return int(v) if v not in (None, '', '—') else None
    except (TypeError, ValueError):
        return None


def _ids(row, i):
    out = []
    for part in str(_cell(row, i) or '').split(','):
        try:
            out.append(int(part))
        except ValueError:
            pass
    return out


def _stamp(val):
    """طابع زمني من التصدير (ISO)، أو None."""
    try:
        moment = datetime.datetime.fromisoformat(_clean(val))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


def _parse_date(val):
    if isinstance(val, datetime.datetime):
        return val.date()
    if isinstance(val, datetime.date):
        return val
    s = _clean(val)[:10]
    if not s:
        return None
    for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    try:                                             # مثل 2026-8-9
        y, m, d = (int(x) for x in s.replace('/', '-').split('-'))
        return datetime.date(y, m, d)
    except (ValueError, TypeError):
        return None


def _reset_pg_sequences():
    if 'postgresql' not in connection.settings_dict.get('ENGINE', ''):
        return
    tables = [
        'halaqat_teacher', 'halaqat_circle', 'halaqat_student', 'halaqat_attendance',
        'halaqat_teacherattendance', 'halaqat_course', 'halaqat_courseattendance',
        'halaqat_courseteacherattendance', 'halaqat_teacherdailyattendance', 'halaqat_sabr',
        'halaqat_recitation',
    ]
    with connection.cursor() as cur:
        for t in tables:
            cur.execute(
                f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), "
                f"COALESCE((SELECT MAX(id) FROM \"{t}\"), 1))"
            )


def import_workbook(wb, mode='merge'):
    """يستورد Workbook (openpyxl) ويعيد [(البيان، العدد المضاف)]. يرفع استثناءً عند الفشل (مع التراجع)."""
    replace = mode == 'replace'

    def sheet(name):
        if name not in wb.sheetnames:
            return []
        return [r for r in wb[name].iter_rows(min_row=2, values_only=True) if r and any(c is not None for c in r)]

    results = []
    cols = _student_columns(wb)
    links = account_links.snapshot()
    links += [(_clean(_cell(r, 0)), _xid(r, 1), _clean(_cell(r, 2))) for r in sheet('حسابات الأساتذة')]

    with transaction.atomic():
        if replace:
            # ملفات Excel القديمة لا تحوي الملاحظات: حذف الطلاب سيمسحها بالتبعية.
            if StudentNote.objects.exists():
                raise ValueError('لا يمكن استبدال الطلاب من Excel مع وجود ملاحظات طلاب؛ استخدم نسخة SQLite لتجنّب فقد الملاحظات.')
            outside = (Student.objects.withdrawn() | Student.objects.filter(circle__isnull=True)
                       | Student.objects.filter(parked_at__isnull=False))
            if cols['state'] is None and outside.exists():
                raise ValueError(
                    f'هذا ملف قديم لا يشمل المفصولين وقائمة الانتظار والحاوية، و«الاستبدال» سيمسحهم '
                    f'({outside.count()} طالباً). استعمل «الدمج» أو نزّل نسخة جديدة.')
            TeacherDailyAttendance.objects.all().delete()
            CourseTeacherAttendance.objects.all().delete()
            CourseAttendance.objects.all().delete()
            Course.objects.all().delete()
            TeacherAttendance.objects.all().delete()
            Attendance.objects.all().delete()
            Sabr.objects.all().delete()
            Recitation.objects.all().delete()
            Student.objects.all().delete()
            Circle.objects.all().delete()
            Teacher.objects.all().delete()

        def existing_match(model, xid, **same):
            """في وضع الدمج: سجل موجود بنفس المعرّف ونفس الاسم ⇒ هو نفسه (ملف من نفس القاعدة)."""
            if replace or xid is None:
                return None
            return model.objects.filter(pk=xid, **same).first()

        # ════════ الأساتذة ════════
        teachers = {}                          # name → Teacher (أول تطابق)
        for t in Teacher.objects.order_by('id'):
            teachers.setdefault(t.name, t)
        t_by_x = {}                            # معرّف التصدير → Teacher
        added = 0
        for row in sheet('الأساتذة'):
            name = _name(_cell(row, 1))
            if not name:
                continue
            xid, phone = _xid(row, 3), _clean(_cell(row, 2))[:PHONE_MAX]
            t = existing_match(Teacher, xid, name=name)
            if t is None and not (replace and xid is not None):
                t = teachers.get(name)
            if t is None:
                t = Teacher.objects.create(name=name, phone=phone)
                teachers.setdefault(name, t)
                added += 1
            elif phone and not t.phone:
                t.phone = phone
                t.save(update_fields=['phone'])
            if xid is not None:
                t_by_x[xid] = t
        results.append(('الأساتذة', added))

        def teacher_ref(xid=None, name=None):
            if xid is not None and xid in t_by_x:
                return t_by_x[xid]
            name = _name(name)
            if not name:
                return None
            if name not in teachers:
                teachers[name] = Teacher.objects.create(name=name)
            return teachers[name]

        # ════════ الحلقات ════════
        circles = {}
        for c in Circle.objects.order_by('id'):
            circles.setdefault(c.name, c)
        c_by_x = {}
        added = 0
        for row in sheet('الحلقات'):
            name = _name(_cell(row, 1))
            if not name:
                continue
            xid = _xid(row, 6)
            c = existing_match(Circle, xid, name=name)
            if c is None and not (replace and xid is not None):
                c = circles.get(name)
            teacher = teacher_ref(_xid(row, 7), _cell(row, 2))
            if c is None:
                try:
                    order = int(_cell(row, 5) or 0)
                except (TypeError, ValueError):
                    order = 0
                c = Circle.objects.create(name=name, teacher=teacher,
                                          description=_clean(_cell(row, 4))[:TEXT_MAX], display_order=order)
                circles.setdefault(name, c)
                added += 1
            elif c.teacher_id is None and teacher:
                c.teacher = teacher
                c.save(update_fields=['teacher'])
            if xid is not None:
                c_by_x[xid] = c
        results.append(('الحلقات', added))

        def circle_ref(xid=None, name=None, create=False):
            if xid is not None and xid in c_by_x:
                return c_by_x[xid]
            name = _name(name)
            if not name:
                return None
            if name not in circles and create:
                circles[name] = Circle.objects.create(name=name)
            return circles.get(name)

        # ════════ الطلاب ════════
        students = {}                          # (name, circle_id) → Student
        students_by_name = {}
        for s in Student.objects.order_by('id'):
            students.setdefault((s.name, s.circle_id), s)
            students_by_name.setdefault(s.name, s)
        s_by_x = {}
        added = 0
        for row in sheet('الطلاب'):
            name = _name(_cell(row, cols['name']))
            circle = circle_ref(_xid(row, cols['circle_xid']), _cell(row, cols['circle']), create=True)
            state = _clean(_cell(row, cols['state']))
            if not name or (not circle and not state):
                continue
            circle_id = circle.id if circle else None
            xid = _xid(row, cols['xid'])
            phone = _clean(_cell(row, cols['phone']))[:PHONE_MAX]
            notes = _clean(_cell(row, cols['notes']))[:TEXT_MAX]
            birth = _parse_date(_cell(row, cols['birth']))
            s = existing_match(Student, xid, name=name)
            if s is None and not (replace and xid is not None):
                s = students.get((name, circle_id))
            phones = {
                'phone': phone,
                'phone_alt1': _clean(_cell(row, cols['phone_alt1']))[:PHONE_MAX],
                'phone_alt2': _clean(_cell(row, cols['phone_alt2']))[:PHONE_MAX],
                'phone_label': _clean(_cell(row, cols['phone_label']))[:LABEL_MAX],
                'phone_alt1_label': _clean(_cell(row, cols['phone_alt1_label']))[:LABEL_MAX],
                'phone_alt2_label': _clean(_cell(row, cols['phone_alt2_label']))[:LABEL_MAX],
            }
            if s is None:
                s = Student.objects.create(name=name, circle=circle, notes=notes,
                                           birth_date=birth, **phones)
                restored = {f: _stamp(_cell(row, cols[f]))
                            for f in ('withdrawn_at', 'waiting_since', 'parked_at')}
                restored['withdrawn_reason'] = _clean(_cell(row, cols['withdrawn_reason']))[:200]
                joined = _parse_date(_cell(row, cols['joined']))
                if joined:
                    restored['joined_at'] = datetime.datetime(
                        joined.year, joined.month, joined.day, tzinfo=datetime.timezone.utc)
                Student.objects.filter(pk=s.pk).update(**restored)
                students.setdefault((name, circle_id), s)
                students_by_name.setdefault(name, s)
                added += 1
            else:
                values = dict(phones, notes=notes, birth_date=birth)
                changed = [f for f, v in values.items() if v and not getattr(s, f)]
                for f in changed:
                    setattr(s, f, values[f])
                if changed:
                    s.save(update_fields=changed + ['updated_at'])
            if xid is not None:
                s_by_x[xid] = s
        results.append(('الطلاب', added))

        def student_ref(xid=None, name=None, circle=None):
            if xid is not None and xid in s_by_x:
                return s_by_x[xid]
            name = _name(name)
            if not name:
                return None
            if circle is not None and (name, circle.id) in students:
                return students[(name, circle.id)]
            return students_by_name.get(name)       # طالب انتقل لاحقاً إلى حلقة أخرى

        # ورقة الأرقام الإضافية وترتيبها تعيد ربط معرّفات الملف بالطلاب المستوردين.
        from .contact_excel import import_contacts_sheet
        def resolve_contact(source_id, name, circle_name):
            student = s_by_x.get(source_id)
            if student is None:
                return None
            if name and student.name != name:
                return None
            if circle_name and (not student.circle_id or student.circle.name != circle_name):
                return None
            return student
        contact_changes = import_contacts_sheet(wb, resolve_contact, update_extras=False)
        if contact_changes:
            results.append(('أرقام التواصل', len(contact_changes)))

        # ════════ السبر ════════
        existing = set(Sabr.objects.values_list('student_id', 'date'))
        objs = []
        for row in sheet('السبر'):
            d = _parse_date(_cell(row, 0))
            s = student_ref(_xid(row, 4), _cell(row, 1), circle_ref(None, _cell(row, 2)))
            if d and s and (s.id, d) not in existing:
                existing.add((s.id, d))
                objs.append(Sabr(student=s, date=d, notes=_clean(_cell(row, 3))))
        Sabr.objects.bulk_create(objs)
        results.append(('السبر', len(objs)))

        # ════════ التسميع ════════
        kind_map = {display: value for value, display in Recitation.KIND_CHOICES}
        grade_map = {display: value for value, display in Recitation.GRADE_CHOICES}
        surah_no = {name: n for n, name, _ in quran.SURAHS}
        rec_existing = set(Recitation.objects.values_list(
            'student_id', 'date', 'from_surah', 'from_ayah', 'to_surah', 'to_ayah'))
        rec_objs = []
        for row in sheet('التسميع'):
            d = _parse_date(_cell(row, 0))
            circle = circle_ref(_xid(row, 11), _cell(row, 2))
            s = student_ref(_xid(row, 10), _cell(row, 1), circle)
            from_surah = _xid(row, 12) or surah_no.get(_clean(_cell(row, 4)))
            to_surah = _xid(row, 13) or surah_no.get(_clean(_cell(row, 6)))
            from_ayah, to_ayah = _xid(row, 5), _xid(row, 7)
            if not (d and s and from_surah and to_surah and from_ayah and to_ayah):
                continue
            if quran.validate_range(from_surah, from_ayah, to_surah, to_ayah):
                continue                                 # نطاق غير صحيح → يُتجاهل
            key = (s.id, d, from_surah, from_ayah, to_surah, to_ayah)
            if key in rec_existing:
                continue
            rec_existing.add(key)
            # أعمدة الصفحات (O و P) — تُستخدم إن وُجدت لاستيراد التسميع بالصفحات كما هو
            from_page = _xid(row, 14) or quran.page_of(from_surah, from_ayah)
            to_page = _xid(row, 15) or quran.page_of(to_surah, to_ayah)
            surah_mode = surah_no.get(_clean(_cell(row, 16))) if _clean(_cell(row, 16)) else None
            rec_objs.append(Recitation(
                student=s, date=d,
                kind=kind_map.get(_clean(_cell(row, 3)), 'new'),
                mode='surah' if surah_mode else 'pages',
                surah=surah_mode,
                from_page=from_page, to_page=to_page,
                from_surah=from_surah, from_ayah=from_ayah, to_surah=to_surah, to_ayah=to_ayah,
                grade=grade_map.get(_clean(_cell(row, 8)), ''), notes=_clean(_cell(row, 9))[:255],
                naqarat=min(max(_xid(row, 18) or 0, 0), 999), raddat=min(max(_xid(row, 19) or 0, 0), 999)))
        Recitation.objects.bulk_create(rec_objs, batch_size=500)
        results.append(('التسميع', len(rec_objs)))

        # ════════ حضور الحلقات ════════
        att_existing = set(Attendance.objects.values_list('student_id', 'date'))
        tatt_existing = set(TeacherAttendance.objects.values_list('teacher_id', 'circle_id', 'date'))
        att_objs, tatt_objs = [], []
        for row in sheet('حضور الحلقات'):
            d = _parse_date(_cell(row, 0))
            kind = _clean(_cell(row, 2))
            circle = circle_ref(_xid(row, 6), _cell(row, 1))
            if not d:
                continue
            status = _status(_cell(row, 4))
            if kind == 'طالب':
                s = student_ref(_xid(row, 5), _cell(row, 3), circle)
                if s and (s.id, d) not in att_existing:
                    att_existing.add((s.id, d))
                    # سجل الحضور مرتبط بالطالب وحده — الحلقة تُقرأ من بطاقة الطالب
                    att_objs.append(Attendance(student=s, date=d, status=status))
            elif kind == 'أستاذ':
                t = teacher_ref(_xid(row, 5), _cell(row, 3))
                circle_id = circle.id if circle else None          # حلقة محذوفة
                if t and (t.id, circle_id, d) not in tatt_existing:
                    tatt_existing.add((t.id, circle_id, d))
                    tatt_objs.append(TeacherAttendance(teacher=t, circle=circle, date=d, status=status))
        Attendance.objects.bulk_create(att_objs, batch_size=1000)
        TeacherAttendance.objects.bulk_create(tatt_objs, batch_size=1000)
        results.append(('حضور الطلاب في الحلقات', len(att_objs)))
        results.append(('حضور الأساتذة في الحلقات', len(tatt_objs)))

        # ════════ الدورات ════════
        courses = {}
        for c in Course.objects.order_by('id'):
            courses.setdefault(c.name, c)
        k_by_x = {}
        added = 0
        for row in sheet('الدورات'):
            name = _name(_cell(row, 1))
            if not name:
                continue
            xid = _xid(row, 5)
            c = existing_match(Course, xid, name=name)
            if c is None and not (replace and xid is not None):
                c = courses.get(name)
            if c is None:
                c = Course.objects.create(name=name, description=_clean(_cell(row, 4))[:TEXT_MAX])
                courses.setdefault(name, c)
                added += 1
            if xid is not None:
                k_by_x[xid] = c
            t_ids = _ids(row, 6)
            if t_ids:
                c.teachers.add(*[t_by_x[i] for i in t_ids if i in t_by_x])
            else:
                for t_name in str(_cell(row, 2) or '').replace(',', '،').split('،'):
                    t = teacher_ref(None, t_name)
                    if t:
                        c.teachers.add(t)
            s_ids = [s_by_x[i] for i in _ids(row, 7) if i in s_by_x]
            if s_ids:
                c.students.add(*s_ids)
        results.append(('الدورات', added))

        def course_ref(xid=None, name=None):
            if xid is not None and xid in k_by_x:
                return k_by_x[xid]
            return courses.get(_name(name))

        # ════════ حضور الدورات ════════
        ca_existing = set(CourseAttendance.objects.values_list('student_id', 'course_id', 'date'))
        cta_existing = set(CourseTeacherAttendance.objects.values_list('teacher_id', 'course_id', 'date'))
        ca_objs, cta_objs, enrolled = [], [], {}
        for row in sheet('حضور الدورات'):
            d = _parse_date(_cell(row, 0))
            course = course_ref(_xid(row, 6), _cell(row, 1))
            kind = _clean(_cell(row, 2))
            if not d or not course:
                continue
            status = _status(_cell(row, 4))
            if kind == 'طالب':
                s = student_ref(_xid(row, 5), _cell(row, 3))
                if s:
                    enrolled.setdefault(course, set()).add(s)
                    if (s.id, course.id, d) not in ca_existing:
                        ca_existing.add((s.id, course.id, d))
                        ca_objs.append(CourseAttendance(student=s, course=course, date=d, status=status))
            elif kind == 'أستاذ':
                t = teacher_ref(_xid(row, 5), _cell(row, 3))
                if t and (t.id, course.id, d) not in cta_existing:
                    cta_existing.add((t.id, course.id, d))
                    cta_objs.append(CourseTeacherAttendance(teacher=t, course=course, date=d, status=status))
        CourseAttendance.objects.bulk_create(ca_objs, batch_size=1000)
        CourseTeacherAttendance.objects.bulk_create(cta_objs, batch_size=1000)
        for course, studs in enrolled.items():
            course.students.add(*studs)
        results.append(('حضور الدورات', len(ca_objs) + len(cta_objs)))

        # ════════ التفقد العام ════════
        g_existing = set(TeacherDailyAttendance.objects.values_list('teacher_id', 'date'))
        g_objs = []
        for row in sheet('التفقد العام'):
            d = _parse_date(_cell(row, 0))
            t = teacher_ref(_xid(row, 3), _cell(row, 1))
            if d and t and (t.id, d) not in g_existing:
                g_existing.add((t.id, d))
                g_objs.append(TeacherDailyAttendance(teacher=t, date=d, status=_status(_cell(row, 2))))
        TeacherDailyAttendance.objects.bulk_create(g_objs)
        results.append(('التفقد العام للأساتذة', len(g_objs)))

        _reset_pg_sequences()
        account_links.restore(links)

    return results
