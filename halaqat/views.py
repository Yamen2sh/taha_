import csv
import collections
import datetime
import io
import json
import logging
import os
import re
from random import randint
import threading
import time

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse, HttpResponse, HttpResponseForbidden
from django.urls import reverse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.db import connection, connections, transaction
from django.db.models import Count
from django.views.decorators.http import require_POST

from . import ai_export, ai_query, cache_utils, quran, schema_guard
from .models import (
    Teacher, Circle, Student, StudentExtraPhone, Attendance, TeacherAttendance,
    Course, CourseAttendance, CourseTeacherAttendance, TeacherDailyAttendance, Sabr, Recitation, AssistantQuery,
    AISettings, PHONE_RELATIONS, PHONE_RELATION_ERROR, relation_allowed,
)
from .forms import CircleForm, StudentForm, CourseForm, WhatsAppAbsentForm, ViewerAccountForm
from .permissions import has_cap
from .roles import (TEACHER_GROUP, VIEWER_GROUP, is_viewer, superuser_required, can_use_student,
                    teacher_of, scoped_circles, can_use_circle, admin_account_required)
from .telegram_utils import (send_telegram_message, send_telegram_document_bytes,
                             queue_telegram_line)
from .whatsapp_utils import (normalize_chat_id, send_whatsapp_text, whatsapp_number_available,
                             wake_whatsapp_service)


@login_required
def home(request):
    """لوحة متابعة مختصرة: الأرقام والتنبيهات ضمن الحلقات المصرح بها فقط."""
    from collections import Counter

    today = timezone.localdate()
    selected_date = min(_parse_date_param(request), today)
    circles = scoped_circles(request.user, cache_utils.circles())
    circle_ids = [c['id'] for c in circles]
    # العدد والحضور والتسميع والتنبيهات تشترك في تعريف واحد للطالب المنتظم.
    students = Student.objects.in_circles().filter(
        waiting_since__isnull=True, circle_id__in=circle_ids)
    student_ids = students.values('id')
    students_by_circle = dict(students.values('circle_id').order_by().annotate(
        count=Count('id')).values_list('circle_id', 'count'))
    attendance = Attendance.objects.filter(date=selected_date, student_id__in=student_ids)
    recorded_by_circle = dict(attendance.values('student__circle_id').order_by().annotate(
        count=Count('id')).values_list('student__circle_id', 'count'))
    status_counts = Counter(dict(attendance.values('status').order_by().annotate(
        count=Count('id')).values_list('status', 'count')))
    total_students = sum(students_by_circle.values())
    total_recorded = sum(status_counts.values())

    # عدم التسجيل مؤشر يحتاج مراجعة، وليس دليلاً على وجود دوام أو على الغياب.
    teachers_done = set(TeacherAttendance.objects.filter(
        date=selected_date, circle_id__in=circle_ids).values_list('teacher_id', 'circle_id'))
    circle_rows = []
    for circle in circles:
        total = students_by_circle.get(circle['id'], 0)
        recorded = recorded_by_circle.get(circle['id'], 0)
        teacher = circle.get('teacher')
        teacher_missing = bool(teacher and (teacher['id'], circle['id']) not in teachers_done)
        state = 'empty' if not total else ('ok' if recorded == total and not teacher_missing else 'pending')
        circle_rows.append({'circle': circle, 'students': total, 'recorded': recorded,
                            'unrecorded': max(0, total - recorded), 'teacher_missing': teacher_missing,
                            'teacher_name': teacher['name'] if teacher else '', 'state': state})
    incomplete_circles = [row for row in circle_rows if row['state'] == 'pending']
    eligible_circles = sum(row['state'] != 'empty' for row in circle_rows)

    # القراءة على الحاضر والمستمع في السرد ليسا طالبين سمّعا صفحات جديدة.
    recitations = (Recitation.objects.filter(date=selected_date, student_id__in=student_ids)
                   .exclude(kind='reading').exclude(partner_role='listener'))
    recitation = {'count': recitations.count(),
                  'students': recitations.values('student_id').order_by().distinct().count(),
                  'pages': _tidy_pages(sum(r.page_amount for r in recitations.only('from_page', 'to_page', 'fraction')))}

    def bounded_int(name, default, minimum, maximum):
        try:
            value = int(request.GET.get(name, default))
        except (TypeError, ValueError):
            return default
        return value if minimum <= value <= maximum else default

    absence_days = bounded_int('absence_days', 30, 7, 365)
    absence_min = bounded_int('absence_min', 3, 2, 30)
    since = selected_date - datetime.timedelta(days=min(absence_days - 1, selected_date.toordinal() - 1))
    repeated = (Attendance.objects.filter(student_id__in=student_ids, status='absent',
                                          date__gte=since, date__lte=selected_date)
                .values('student_id', 'student__name', 'student__circle__name').order_by()
                .annotate(total=Count('id')).filter(total__gte=absence_min)
                .order_by('-total', 'student__name', 'student_id'))
    recent_since = selected_date - datetime.timedelta(days=min(6, selected_date.toordinal() - 1))
    recent = (students.filter(joined_at__date__gte=recent_since,
                              joined_at__date__lte=selected_date)
              .select_related('circle').order_by('-joined_at', 'name', 'id'))
    is_admin_account = teacher_of(request.user) is None
    waiting_count = Student.objects.waiting().count() if is_admin_account else None
    show_all_absences = request.GET.get('show_absences') == '1'
    show_all_new = request.GET.get('show_new') == '1'
    context = {
        'active_nav': 'home', 'selected_date': selected_date, 'today': today,
        'is_admin_account': is_admin_account,
        'circle_rows': circle_rows, 'incomplete_circles': incomplete_circles,
        'eligible_circles': eligible_circles,
        'total_students': total_students, 'total_recorded': total_recorded,
        'counts': {'present': status_counts['present'], 'late': status_counts['late'],
                   'excused': status_counts['excused'], 'absent': status_counts['absent'],
                   'unrecorded': max(0, total_students - total_recorded)},
        'recitation': recitation,
        'repeated_absences': list(repeated if show_all_absences else repeated[:5]),
        'repeated_count': repeated.count(), 'show_all_absences': show_all_absences,
        'absence_days': absence_days, 'absence_min': absence_min,
        'new_students': list(recent if show_all_new else recent[:5]),
        'new_count': recent.count(), 'show_all_new': show_all_new,
        'waiting_count': waiting_count,
    }
    from django.core.paginator import Paginator
    from . import student_notes
    notes_page = Paginator(student_notes.visible_notes(request.user), 25).get_page(request.GET.get('notes_page'))
    for note in notes_page:
        note.user_can_edit = student_notes.can_edit(request.user, note)
    context['notes_page'] = notes_page
    # القائمة في الصفحة الرئيسية للطلاب المنتظمين؛ تبقى الملاحظات السابقة محفوظة.
    note_students = student_notes.accessible_students(request.user).in_circles().filter(waiting_since__isnull=True)
    context['note_students'] = note_students.select_related('circle').order_by('name', 'id')
    return render(request, 'halaqat/home.html', context)


@login_required
def service_worker(request):
    """ملف Service Worker من جِذر الموقع (ليكون نطاقه كل الصفحات)."""
    path = settings.BASE_DIR / 'halaqat' / 'static' / 'halaqat' / 'sw.js'
    with open(path, 'r', encoding='utf-8') as fh:
        body = fh.read()
    resp = HttpResponse(body, content_type='application/javascript; charset=utf-8')
    resp['Service-Worker-Allowed'] = '/'
    resp['Cache-Control'] = 'no-cache'
    return resp


@login_required
def help_page(request):
    return render(request, 'halaqat/help.html', {'active_nav': 'help'})


def _circles_overview(user=None):
    """
    بيانات بطاقات الحلقات (تُستخدم في «الدورات القرآنية» بعد دمج تبويب «الحلقات»).
    البيانات الثابتة من الكاش + استعلامان مجمّعان فقط لحضور اليوم.
    """
    from collections import Counter
    # بطاقات الحلقات: حساب الأستاذ يرى حلقاته فقط (المدير يرى الكل)
    circles = scoped_circles(user, cache_utils.circles()) if user is not None else cache_utils.circles()
    today = timezone.localdate()

    by_circle = {}
    for row in (Attendance.objects.filter(date=today, student__circle__isnull=False)
                .values('student__circle_id', 'status').annotate(c=Count('id'))):
        by_circle.setdefault(row['student__circle_id'], Counter())[row['status']] += row['c']
    teacher_done = set(TeacherAttendance.objects.filter(date=today).values_list('teacher_id', 'circle_id'))

    circle_cards = []
    for circle in circles:
        cnt = by_circle.get(circle['id'], Counter())
        recorded_students = sum(cnt.values())
        present_today = cnt['present'] + cnt['late']
        counted = recorded_students - cnt['excused']
        rate = None
        if recorded_students and counted:
            rate = round((present_today / counted) * 100)

        # اكتمال التسجيل: كل الطلاب + أستاذ الحلقة (الربط المؤقت لا يغيّر أستاذها)
        total = circle['students']
        recorded = recorded_students
        teacher_id = circle['teacher']['id'] if circle['teacher'] else None
        if teacher_id:
            total += 1
            if (teacher_id, circle['id']) in teacher_done:
                recorded += 1
        if total == 0:
            card_status = 'empty'
        elif recorded >= total:
            card_status = 'complete'
        else:
            card_status = 'incomplete'

        circle_cards.append({
            'circle': circle,
            'student_count': circle['students'],
            'today_rate': rate,
            'card_status': card_status,
            'progress_total': total,
            'progress_recorded': recorded,
        })
    return {
        'circle_cards': circle_cards,
        'total_circles': len(circles),
        'total_students': sum(c['students'] for c in circles),
        'today': today,
    }


@login_required
def circles_list(request):
    """«الحلقات» صارت جزءاً من «الدورات القرآنية»: نفس المحتوى على المسار الجديد."""
    return redirect(reverse('recitation_page') + '#circles', permanent=True)


HISTORY_WEEKS = 4   # عدد الأسابيع السابقة المعروضة مباشرة بجانب كل طالب


def _week_start(d):
    """بداية الأسبوع (السبت)."""
    return d - datetime.timedelta(days=(d.weekday() + 2) % 7)


def _attendance_history(model, scope, student_ids, before_date, weeks=HISTORY_WEEKS):
    """
    حضور آخر `weeks` أسابيع (الأسبوع الحالي + السابقة) قبل التاريخ المحدد، مجمّعاً بالأسابيع.
    أيام كل أسبوع = الأيام التي سُجّل فيها حضور ضمن نفس الحلقة/الدورة.
    scope مثل {'circle': circle} أو {'course': course}.
    يعيد {student_id: {'weeks': [{'start', 'cells': [{'date','status'}]}], 'rate': int|None}}.
    """
    first_week = _week_start(before_date) - datetime.timedelta(days=7 * (weeks - 1))
    dates = sorted(set(
        model.objects.filter(date__gte=first_week, date__lt=before_date, **scope)
        .values_list('date', flat=True)
    ))
    by_student = {}
    if dates:
        for sid, d, st in model.objects.filter(
            date__in=dates, student_id__in=student_ids, **scope
        ).values_list('student_id', 'date', 'status'):
            by_student.setdefault(sid, {})[d] = st
    return _build_history(dates, by_student, student_ids, first_week, weeks)


def _build_history(dates, by_student, student_ids, first_week, weeks):
    """يبني ناتج _attendance_history من تواريخ الحلقة وحالات الطلاب (بلا أي استعلام)."""
    week_starts = [first_week + datetime.timedelta(days=7 * i) for i in range(weeks)]
    out = {}
    for sid in student_ids:
        recs = by_student.get(sid, {})
        wk = []
        counted = []
        for ws in week_starts:
            cells = [{'date': d, 'status': recs.get(d)} for d in dates if ws <= d < ws + datetime.timedelta(days=7)]
            counted += [c['status'] for c in cells if c['status'] in ('present', 'late', 'absent')]
            wk.append({'start': ws, 'cells': cells})
        rate = round(sum(1 for x in counted if x != 'absent') / len(counted) * 100) if counted else None
        out[sid] = {'weeks': wk, 'rate': rate}
    return out


def _attendance_history_by_circle(ids_by_circle, before_date, weeks=HISTORY_WEEKS):
    """
    نفس _attendance_history(Attendance, {'student__circle': c}, ids, before_date) لعدة حلقات دفعة واحدة
    (استعلامان إجمالاً بدل استعلامين لكل حلقة). ids_by_circle = {circle_id: [student ids]}.
    """
    first_week = _week_start(before_date) - datetime.timedelta(days=7 * (weeks - 1))
    circle_dates = {}
    for cid, d in (Attendance.objects
                   .filter(date__gte=first_week, date__lt=before_date, student__circle_id__in=list(ids_by_circle))
                   .order_by().values_list('student__circle_id', 'date').distinct()):
        circle_dates.setdefault(cid, set()).add(d)
    all_ids = [sid for ids in ids_by_circle.values() for sid in ids]
    rows_by_student = {}
    if circle_dates and all_ids:
        for sid, d, st in (Attendance.objects
                           .filter(date__gte=first_week, date__lt=before_date, student_id__in=all_ids)
                           .order_by().values_list('student_id', 'date', 'status')):
            rows_by_student.setdefault(sid, {})[d] = st
    result = {}
    for cid, ids in ids_by_circle.items():
        dates = sorted(circle_dates.get(cid, ()))
        allowed = set(dates)
        by_student = {sid: {d: st for d, st in rows_by_student.get(sid, {}).items() if d in allowed}
                      for sid in ids}
        result[cid] = _build_history(dates, by_student, ids, first_week, weeks)
    return result


def _absence_counts(student_ids, before_date):
    """
    {student_id: (غيابات آخر 7 أيام، غيابات آخر 30 يوماً)} حتى `before_date` شاملاً، باستعلام تجميعي واحد.
    مطابق تماماً لـ Student.absence_count(7/30, before_date) لكن لكل الطلاب دفعة واحدة.
    """
    from django.db.models import Q
    ids = list(student_ids)
    if not ids:
        return {}
    since30 = before_date - datetime.timedelta(days=29)
    since7 = before_date - datetime.timedelta(days=6)
    rows = (Attendance.objects
            .filter(student_id__in=ids, status='absent', date__gte=since30, date__lte=before_date)
            .order_by().values('student_id')
            .annotate(week=Count('id', filter=Q(date__gte=since7)), month=Count('id')))
    return {r['student_id']: (r['week'], r['month']) for r in rows}


@login_required
def circle_detail(request, circle_id):
    circle = get_object_or_404(Circle, pk=circle_id)
    if not can_use_circle(request.user, circle.id):
        messages.error(request, 'هذه الحلقة ليست ضمن حلقاتك.')
        return redirect('recitation_page')
    students = circle.current_students()          # المفصولون والموقوفون خارج القائمة وكل عدد

    # تحديد التاريخ المعروض (اليوم افتراضياً، أو من ?date=YYYY-MM-DD)
    date_str = request.GET.get('date')
    if date_str:
        try:
            selected_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            selected_date = timezone.localdate()
    else:
        selected_date = timezone.localdate()

    # جلب الحالات الحالية لهذا اليوم
    existing = {
        a.student_id: a.status
        for a in Attendance.objects.filter(student__circle=circle, date=selected_date)
    }

    history = _attendance_history(Attendance, {'student__circle': circle}, [s.id for s in students], selected_date)
    student_rows = []
    for student in students:
        student_rows.append({
            'student': student,
            'status': existing.get(student.id, ''),  # فارغ = لم يُسجَّل بعد
            'history': history.get(student.id),
        })

    present_count = sum(1 for s in student_rows if s['status'] == 'present')
    late_count = sum(1 for s in student_rows if s['status'] == 'late')
    absent_count = sum(1 for s in student_rows if s['status'] == 'absent')
    excused_count = sum(1 for s in student_rows if s['status'] == 'excused')

    # الحلقة تبقى باسم أستاذها حتى مع وجود بديل مؤقت
    day_teacher = circle.teacher_on(selected_date)
    teacher_status = ''
    if day_teacher:
        ta = TeacherAttendance.objects.filter(
            teacher=day_teacher, circle=circle, date=selected_date
        ).first()
        teacher_status = ta.status if ta else ''

    # للتنقل بين الحلقات دون الخروج من الصفحة (أزرار سابق/تالي + قائمة منسدلة)
    all_circles = cache_utils.circles()
    ids = [c['id'] for c in all_circles]
    idx = ids.index(circle.id) if circle.id in ids else None
    prev_circle = all_circles[idx - 1] if idx is not None and idx > 0 else None
    next_circle = all_circles[idx + 1] if idx is not None and idx < len(all_circles) - 1 else None

    context = {
        'circle': circle,
        'student_rows': student_rows,
        'selected_date': selected_date,
        'present_count': present_count,
        'late_count': late_count,
        'absent_count': absent_count,
        'excused_count': excused_count,
        'attendance_rate_30d': circle.attendance_rate(30),
        'teacher_status': teacher_status,
        'day_teacher': day_teacher,
        'day_teacher_is_substitute': circle.is_substituted_on(selected_date),
        'substitute_note': (circle.substitute_teacher if circle.is_substituted_on(selected_date) else None),
        'all_circles': all_circles,
        'prev_circle': prev_circle,
        'next_circle': next_circle,
        'active_nav': 'circles',
    }
    return render(request, 'halaqat/circle_detail.html', context)


@login_required
@require_POST
def save_attendance(request, circle_id):
    """حفظ فوري لحالة حضور طالب أو الأستاذ عبر AJAX - بدون زر حفظ."""
    circle = get_object_or_404(Circle, pk=circle_id)
    if not can_use_circle(request.user, circle.id):
        return JsonResponse({'ok': False, 'error': 'هذه الحلقة ليست ضمن حلقاتك.'}, status=403)
    kind = request.POST.get('kind', 'student')
    entity_id = request.POST.get('entity_id')
    status = request.POST.get('status')
    date_str = request.POST.get('date')

    if status not in dict(Attendance.STATUS_CHOICES):
        return JsonResponse({'ok': False, 'error': 'حالة غير صالحة'}, status=400)

    try:
        selected_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return JsonResponse({'ok': False, 'error': 'تاريخ غير صالح'}, status=400)

    if kind == 'teacher':
        teacher = circle.teacher_on(selected_date)
        if not teacher or str(teacher.id) != str(entity_id):
            return JsonResponse({'ok': False, 'error': 'لا يوجد أستاذ مطابق لهذه الحلقة في هذا اليوم'}, status=400)
        TeacherAttendance.objects.update_or_create(
            teacher=teacher, circle=circle, date=selected_date,
            defaults={'status': status},
        )
    else:
        entity_pk = _pk_or_none(entity_id)
        if entity_pk is None:
            return JsonResponse({'ok': False, 'error': 'معرّف غير صالح'}, status=400)
        # المفصول والموقوف خارج الحلقة: لا يُسجَّل لهما حضور من صفحتها
        student = get_object_or_404(Student, pk=entity_pk, circle=circle,
                                    withdrawn_at__isnull=True, parked_at__isnull=True)
        Attendance.objects.update_or_create(
            student=student, date=selected_date,
            defaults={'status': status},
        )

    records = Attendance.objects.filter(student__circle=circle, date=selected_date)
    counts = {
        'present': records.filter(status='present').count(),
        'late': records.filter(status='late').count(),
        'absent': records.filter(status='absent').count(),
        'excused': records.filter(status='excused').count(),
    }
    return JsonResponse({'ok': True, 'counts': counts})


# ============================================================
#  الدورات والدروس الإضافية (فئة محددة من الطلاب، حضور مستقل)
# ============================================================

def _course_cards(user, today):
    """بطاقات الدورات (مشتركة بين الصفحة والواجهة البرمجية): عدد الطلاب ونسبة حضور اليوم وحالة التسجيل."""
    courses = _own_courses(user, Course.objects.prefetch_related('teachers', 'students'))
    course_cards = []
    for course in courses:
        total_students = course.student_count
        today_records = CourseAttendance.objects.filter(course=course, date=today)
        present_today = today_records.filter(status__in=['present', 'late']).count()
        rate = None
        if today_records.exists():
            counted = today_records.exclude(status='excused').count()
            rate = round((present_today / counted) * 100) if counted else None

        progress = course.attendance_progress(today)
        if progress['total'] == 0:
            card_status = 'empty'
        elif progress['complete']:
            card_status = 'complete'
        else:
            card_status = 'incomplete'

        course_cards.append({
            'course': course,
            'student_count': total_students,
            'today_rate': rate,
            'card_status': card_status,
        })
    return courses, course_cards


@login_required
def courses_list(request):
    today = timezone.localdate()
    courses, course_cards = _course_cards(request.user, today)

    context = {
        'course_cards': course_cards,
        'total_courses': courses.count(),
        'today': today,
        'active_nav': 'courses',
    }
    return render(request, 'halaqat/courses_list.html', context)


@login_required
def course_detail(request, course_id):
    course = get_object_or_404(_own_courses(request.user, Course.objects.all()), pk=course_id)
    students = course.current_students().select_related('circle').order_by('name')

    date_str = request.GET.get('date')
    if date_str:
        try:
            selected_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            selected_date = timezone.localdate()
    else:
        selected_date = timezone.localdate()

    existing = {
        a.student_id: a.status
        for a in CourseAttendance.objects.filter(course=course, date=selected_date)
    }

    students = list(students)
    history = _attendance_history(CourseAttendance, {'course': course}, [s.id for s in students], selected_date)
    student_rows = []
    for student in students:
        student_rows.append({
            'student': student,
            'status': existing.get(student.id, ''),
            'history': history.get(student.id),
        })

    present_count = sum(1 for s in student_rows if s['status'] == 'present')
    late_count = sum(1 for s in student_rows if s['status'] == 'late')
    absent_count = sum(1 for s in student_rows if s['status'] == 'absent')
    excused_count = sum(1 for s in student_rows if s['status'] == 'excused')

    teacher_rows = []
    for teacher in course.teachers.all():
        cta = CourseTeacherAttendance.objects.filter(
            teacher=teacher, course=course, date=selected_date
        ).first()
        teacher_rows.append({
            'teacher': teacher,
            'status': cta.status if cta else '',
        })

    all_courses = list(Course.objects.order_by('name'))
    ids = [c.id for c in all_courses]
    idx = ids.index(course.id) if course.id in ids else None
    prev_course = all_courses[idx - 1] if idx is not None and idx > 0 else None
    next_course = all_courses[idx + 1] if idx is not None and idx < len(all_courses) - 1 else None

    context = {
        'course': course,
        'student_rows': student_rows,
        'selected_date': selected_date,
        'present_count': present_count,
        'late_count': late_count,
        'absent_count': absent_count,
        'excused_count': excused_count,
        'attendance_rate_30d': course.attendance_rate(30),
        'teacher_rows': teacher_rows,
        'all_courses': all_courses,
        'prev_course': prev_course,
        'next_course': next_course,
        'active_nav': 'courses',
    }
    return render(request, 'halaqat/course_detail.html', context)


@login_required
@require_POST
def save_course_attendance(request, course_id):
    """حفظ فوري لحالة حضور طالب أو الأستاذ ضمن دورة/درس إضافي عبر AJAX."""
    course = get_object_or_404(_own_courses(request.user, Course.objects.all()), pk=course_id)
    kind = request.POST.get('kind', 'student')
    entity_id = request.POST.get('entity_id')
    status = request.POST.get('status')
    date_str = request.POST.get('date')

    if status not in dict(Attendance.STATUS_CHOICES):
        return JsonResponse({'ok': False, 'error': 'حالة غير صالحة'}, status=400)

    try:
        selected_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return JsonResponse({'ok': False, 'error': 'تاريخ غير صالح'}, status=400)

    entity_pk = _pk_or_none(entity_id)
    if entity_pk is None:
        return JsonResponse({'ok': False, 'error': 'معرّف غير صالح'}, status=400)

    if kind == 'teacher':
        teacher = get_object_or_404(Teacher, pk=entity_pk)
        if not course.teachers.filter(pk=teacher.pk).exists():
            return JsonResponse({'ok': False, 'error': 'لا يوجد أستاذ مطابق لهذه الدورة'}, status=400)
        CourseTeacherAttendance.objects.update_or_create(
            teacher=teacher, course=course, date=selected_date,
            defaults={'status': status},
        )
    else:
        student = get_object_or_404(Student, pk=entity_pk)
        if not course.current_students().filter(pk=student.pk).exists():
            return JsonResponse({'ok': False, 'error': 'الطالب ليس ضمن هذه الدورة'}, status=400)
        CourseAttendance.objects.update_or_create(
            student=student, course=course, date=selected_date,
            defaults={'status': status},
        )

    records = CourseAttendance.objects.filter(course=course, date=selected_date)
    counts = {
        'present': records.filter(status='present').count(),
        'late': records.filter(status='late').count(),
        'absent': records.filter(status='absent').count(),
        'excused': records.filter(status='excused').count(),
    }
    return JsonResponse({'ok': True, 'counts': counts})


@admin_account_required
def edit_course(request, pk):
    course = get_object_or_404(Course, pk=pk)
    if request.method == 'POST':
        form = CourseForm(request.POST, instance=course)
        if form.is_valid():
            form.save()
            messages.success(request, 'تم تحديث بيانات الدورة بنجاح.')
            _log_admin_action(request, f'✏️ تعديل دورة/درس: {course.name}')
            return redirect('admin_panel')
    else:
        form = CourseForm(instance=course)

    context = {
        'form': form,
        'course': course,
        'active_nav': 'admin',
    }
    return render(request, 'halaqat/edit_course.html', context)


@admin_account_required
@require_POST
def delete_course(request, pk):
    course = get_object_or_404(Course, pk=pk)
    name = course.name
    course.delete()
    messages.success(request, f'تم حذف "{name}" وجميع سجلات حضورها.')
    _log_admin_action(request, f'🗑 حذف دورة/درس: {name}')
    return redirect('admin_panel')


# ============================================================
#  صفحة الأساتذة (المرتبطون بحلقة/دورة وغير المرتبطين) وتفقدهم العام
# ============================================================

@login_required
def teachers_list(request):
    """تعرض الأساتذة غير المرتبطين فقط، مع إمكانية تسجيل تفقد عام لمن لم يُؤخذ له حضور اليوم."""
    selected_date = _parse_date_param(request)
    teachers = cache_utils.free_teachers()                 # من الكاش
    general = dict(TeacherDailyAttendance.objects.filter(
        date=selected_date, teacher_id__in=[t['id'] for t in teachers],
    ).values_list('teacher_id', 'status'))                 # استعلام واحد لكل الأساتذة

    rows = []
    for teacher in teachers:
        rows.append({
            'teacher': teacher,
            'general_status': general.get(teacher['id'], ''),
            'context_notes': [],
            'has_any_record': teacher['id'] in general,
        })

    context = {
        'rows': rows,
        'selected_date': selected_date,
        'total_teachers': len(teachers),
        'unrecorded_count': sum(1 for r in rows if not r['has_any_record']),
        'active_nav': 'teachers',
    }
    return render(request, 'halaqat/teachers_list.html', context)


@login_required
@require_POST
def save_teacher_attendance_general(request):
    """حفظ فوري لتفقد عام لأستاذ عبر AJAX.

    إن كان الأستاذ مرتبطاً بحلقة أو دورة، نحفظ الحالة في سجلات الحضور المرتبطة بها
    لتُزامَن مع صفحات الحلقة/الدورة. وإلا نحفظ تفقداً عاماً فقط.
    """
    entity_id = request.POST.get('entity_id')
    status = request.POST.get('status')
    date_str = request.POST.get('date')

    if status not in dict(Attendance.STATUS_CHOICES):
        return JsonResponse({'ok': False, 'error': 'حالة غير صالحة'}, status=400)

    try:
        selected_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return JsonResponse({'ok': False, 'error': 'تاريخ غير صالح'}, status=400)

    entity_pk = _pk_or_none(entity_id)
    if entity_pk is None:
        return JsonResponse({'ok': False, 'error': 'معرّف غير صالح'}, status=400)
    teacher = get_object_or_404(Teacher, pk=entity_pk)
    own = teacher_of(request.user)
    if own is not None and own.id != teacher.id:
        return JsonResponse({'ok': False, 'error': 'يسجّل الأستاذ تفقده فقط.'}, status=403)
    linked_circles = teacher.circles.all()
    linked_courses = teacher.courses.all()

    if linked_circles.exists() or linked_courses.exists():
        for circle in linked_circles:
            TeacherAttendance.objects.update_or_create(
                teacher=teacher, circle=circle, date=selected_date,
                defaults={'status': status},
            )
        for course in linked_courses:
            CourseTeacherAttendance.objects.update_or_create(
                teacher=teacher, course=course, date=selected_date,
                defaults={'status': status},
            )
    else:
        TeacherDailyAttendance.objects.update_or_create(
            teacher=teacher, date=selected_date,
            defaults={'status': status},
        )

    return JsonResponse({'ok': True})


@admin_account_required
@require_POST
def delete_teacher(request, pk):
    """حذف أستاذ (متاح فقط إن لم يكن مرتبطاً بأي حلقة أو دورة حالياً، لتفادي فقدان البيانات بالخطأ)."""
    teacher = get_object_or_404(Teacher, pk=pk)
    if teacher.circles.exists() or teacher.courses.exists():
        messages.error(request, f'لا يمكن حذف «{teacher.name}» لأنه مرتبط بحلقة أو دورة. عدّل الحلقة/الدورة أولاً.')
    else:
        name = teacher.name
        teacher.delete()
        messages.success(request, f'تم حذف الأستاذ «{name}».')
        _log_admin_action(request, f'🗑 حذف أستاذ: {name}')
    return redirect('teachers_list')


def _send_whatsapp_absent_messages(selected_date, circle, message_template, selected_ids=None, expected_phones=None):
    """
    إرسال رسائل الغياب بشكل متسلسل (يُنفَّذ داخل خيط) مع تأخير بعد كل نجاح.

    الأرقام: لكل طالب أرقام حسب الأولوية. نجرّب الأول، فإن تعذّر
    الإرسال — أو ثبت أن الرقم ليس على واتساب — ننتقل تلقائياً إلى الرقم التالي.
    """
    records = Attendance.objects.filter(date=selected_date, status='absent',
                                        student__circle__isnull=False,
                                        student__withdrawn_at__isnull=True,
                                        student__parked_at__isnull=True,
                                        student__waiting_since__isnull=True)
    if circle:
        records = records.filter(student__circle=circle)
    if selected_ids is not None:
        records = records.filter(student_id__in=selected_ids)
    records = list(records.select_related('student', 'student__circle').prefetch_related('student__extra_phones')
                   .order_by('student__circle__name', 'student__name'))

    sent = []            # (الاسم، الرقم الذي نجح)
    failed_names = []
    skipped_names = []
    no_whatsapp = []     # أرقام صحيحة لكن غير مسجّلة على واتساب
    checked_total = 0

    for index, record in enumerate(records):
        student = record.student
        phones = student.phones()          # الأساسي ثم الأرقام الاحتياطية بالترتيب
        expected = expected_phones.get(str(student.pk)) if expected_phones is not None else None
        if expected_phones is not None and (not expected or phones != expected['phones']
                or student.name != expected['name'] or student.circle_id != expected['circle_id']
                or student.phone_entries() != expected['entries']):
            skipped_names.append(f'{student.name} (تغيرت بيانات التواصل بعد التأكيد)')
            continue
        if not phones:
            skipped_names.append(student.name)          # «-» = رقم ناقص لا فشل
            continue

        circle_name = student.circle.name if student.circle_id else ''
        text = message_template.format(
            student_name=student.name,
            circle_name=circle_name,
            date=selected_date.strftime('%Y-%m-%d'),
            week_absences=student.absence_count(7, selected_date),
            month_absences=student.absence_count(30, selected_date),
        )

        delivered_to = ''
        for phone in phones:
            chat_id = normalize_chat_id(phone)
            if not chat_id:
                continue
            # فحص توفّر الرقم على واتساب (إن كانت الخدمة تدعمه) — نتجاوز غير المتوفّر فوراً
            checked_total += 1
            available = whatsapp_number_available(chat_id)
            if available is False:
                no_whatsapp.append(f'{student.name} ({phone})')
                continue
            if send_whatsapp_text(chat_id, text):
                delivered_to = phone
                break

        if delivered_to:
            sent.append(f'{student.name} ← {delivered_to}' if len(phones) > 1 else student.name)
            if index != len(records) - 1:
                time.sleep(randint(1, 10))
        else:
            failed_names.append(student.name)

    summary_lines = [
        f'📤 تقرير إرسال واتساب للغياب ({selected_date.strftime("%Y-%m-%d")})',
    ]
    if circle:
        summary_lines.append(f'الحلقة: {circle.name}')
    summary_lines.append(f'✅ نجح: {", ".join(sent) if sent else "لا يوجد"}')
    summary_lines.append(f'❌ فشل في كل الأرقام: {", ".join(failed_names) if failed_names else "لا يوجد"}')
    if no_whatsapp:
        summary_lines.append(f'📵 أرقام ليست على واتساب: {", ".join(no_whatsapp)}')
    if skipped_names:
        summary_lines.append(f'⏭ أرقام ناقصة/غير صالحة: {", ".join(skipped_names)}')
    if checked_total:
        summary_lines.append(f'🔎 أرقام جُرِّبت: {checked_total}')

    send_telegram_message('\n'.join(summary_lines))


_WHATSAPP_SEND_LOCK = threading.Lock()      # عملية إرسال واحدة في وقت واحد (يمنع تكرار الرسائل لأولياء الأمور)


def _queue_whatsapp_absent_messages(selected_date, circle, message_template, selected_ids=None, expected_phones=None):
    """مدخل الخيط: ينفّذ الإرسال، ويحرّر القفل ويُغلق اتصالات قاعدة البيانات حتى عند الفشل."""
    try:
        start = time.monotonic()
        if wake_whatsapp_service():
            # مهلة إيقاظ تبدأ من أول طلب، دون تأخير طلب الويب نفسه.
            time.sleep(max(0, 60 - (time.monotonic() - start)))
        if selected_ids is None:
            _send_whatsapp_absent_messages(selected_date, circle, message_template)
        else:
            _send_whatsapp_absent_messages(selected_date, circle, message_template, selected_ids, expected_phones)
    except Exception:                               # noqa: BLE001 — الخيط لا يملك من يلتقط خطأه
        logging.getLogger(__name__).exception('فشل إرسال رسائل الغياب عبر واتساب')
        try:
            send_telegram_message('❌ تعذّر إكمال إرسال رسائل الغياب عبر واتساب بسبب خطأ غير متوقع (راجع سجلات الخادم).')
        except Exception:                           # noqa: BLE001
            pass
    finally:
        _WHATSAPP_SEND_LOCK.release()
        connections.close_all()


@admin_account_required
def admin_panel(request):
    circle_form = CircleForm()
    student_form = StudentForm()
    course_form = CourseForm()
    whatsapp_form = WhatsAppAbsentForm()
    viewer_form = ViewerAccountForm()

    if request.method == 'POST':
        if 'submit_circle' in request.POST:
            circle_form = CircleForm(request.POST)
            if circle_form.is_valid():
                circle_form.save()
                messages.success(request, 'تمت إضافة الحلقة بنجاح.')
                return redirect('admin_panel')
        elif 'submit_student' in request.POST:
            student_form = StudentForm(request.POST)
            if student_form.is_valid():
                student = student_form.save(commit=False)
                if student.circle_id is None:
                    # بلا حلقة ⇒ قائمة الانتظار: بكل بياناته، وبلا سجلات حضور/غياب.
                    student.waiting_since = timezone.now()
                else:
                    student.waiting_since = None
                student.save()
                if student.circle_id is None:
                    messages.success(request, f'سُجّل «{student.name}» في قائمة الانتظار — '
                                              f'لا سجلات حضور حتى يُسند إلى حلقة.')
                else:
                    messages.success(request, f'تمت إضافة الطالب «{student.name}» إلى {student.circle.name}.')
                return redirect('admin_panel')
        elif 'submit_course' in request.POST:
            course_form = CourseForm(request.POST)
            if course_form.is_valid():
                course_form.save()
                messages.success(request, 'تمت إضافة الدورة/الدرس بنجاح.')
                return redirect('admin_panel')
        elif 'submit_viewer' in request.POST:
            viewer_form = ViewerAccountForm(request.POST)
            if viewer_form.is_valid():
                from django.contrib.auth import get_user_model
                from django.contrib.auth.models import Group
                group, _ = Group.objects.get_or_create(name=VIEWER_GROUP)
                user = get_user_model().objects.create_user(
                    username=viewer_form.cleaned_data['username'],
                    password=viewer_form.cleaned_data['password'],
                )
                user.groups.add(group)
                messages.success(request, f'تم إنشاء حساب المشاهد «{user.username}».')
                _log_admin_action(request, f'👁 إنشاء حساب مشاهد: {user.username}')
                return redirect('admin_panel')
        elif 'submit_whatsapp_absent' in request.POST:
            # الخطوة الأولى معاينة فقط؛ لا يُرسل أي طلب واتساب هنا.
            from django.core import signing
            whatsapp_form = WhatsAppAbsentForm(request.POST)
            if whatsapp_form.is_valid():
                day = whatsapp_form.cleaned_data['date']
                circle = whatsapp_form.cleaned_data['circle']
                allowed = [c['id'] for c in scoped_circles(request.user, cache_utils.circles())]
                if circle and circle.id not in allowed:
                    messages.error(request, 'لا تملك صلاحية إرسال رسائل هذه الحلقة.')
                    return redirect('admin_panel')
                records = Attendance.objects.filter(
                    date=day, status='absent', student__circle_id__in=allowed,
                    student__withdrawn_at__isnull=True, student__parked_at__isnull=True,
                    student__waiting_since__isnull=True,
                ).select_related('student', 'student__circle').prefetch_related('student__extra_phones').order_by('student__circle__name', 'student__name', 'student_id')
                if circle:
                    records = records.filter(student__circle=circle)
                people = [{'id': r.student_id, 'name': r.student.name,
                           'circle': r.student.circle.name, 'circle_id': r.student.circle_id,
                           'phones': r.student.phones(), 'entries': r.student.phone_entries(),
                           'can_send': any(normalize_chat_id(p) for p in r.student.phones())}
                          for r in records]
                import secrets
                data = {'user': request.user.pk, 'date': day.isoformat(),
                        'circle': circle.pk if circle else None,
                        'message': whatsapp_form.cleaned_data['message'],
                        'people': people, 'nonce': secrets.token_hex(24)}
                return render(request, 'halaqat/whatsapp_preview.html', {
                    'people': people, 'day': day, 'circle': circle,
                    'message_text': data['message'],
                    'token': signing.dumps(data, salt='whatsapp-preview', compress=True),
                })
        elif 'confirm_whatsapp_absent' in request.POST:
            from django.core import signing
            from django.core.cache import cache
            try:
                data = signing.loads(request.POST.get('preview_token', ''), salt='whatsapp-preview', max_age=1800)
                if data['user'] != request.user.pk:
                    raise ValueError('wrong user')
                day = datetime.date.fromisoformat(data['date'])
                selected = {int(pk) for pk in request.POST.getlist('recipients')}
                candidates = {int(p['id']): p for p in data['people']}
                if not selected or not selected.issubset(candidates):
                    raise ValueError('invalid recipients')
                allowed = {c['id'] for c in scoped_circles(request.user, cache_utils.circles())}
                circle = Circle.objects.filter(pk=data['circle']).first() if data['circle'] else None
                if data['circle'] and (not circle or circle.pk not in allowed):
                    raise ValueError('circle no longer allowed')
                records = Attendance.objects.filter(
                    date=day, status='absent', student_id__in=selected,
                    student__circle_id__in=allowed, student__withdrawn_at__isnull=True,
                    student__parked_at__isnull=True, student__waiting_since__isnull=True,
                ).select_related('student', 'student__circle').prefetch_related('student__extra_phones')
                current = {r.student_id: r.student for r in records}
                if set(current) != selected or any(
                    not candidates[pk]['can_send'] or current[pk].phones() != candidates[pk]['phones']
                    or current[pk].phone_entries() != candidates[pk]['entries']
                    or current[pk].name != candidates[pk]['name']
                    or current[pk].circle_id != candidates[pk]['circle_id'] for pk in selected
                ):
                    raise ValueError('recipients changed')
            except (signing.BadSignature, ValueError, TypeError, KeyError, OverflowError):
                messages.error(request, 'انتهت المعاينة أو تغيرت بيانات المستلمين؛ أعد المعاينة قبل الإرسال.')
                return redirect('admin_panel')
            if not _WHATSAPP_SEND_LOCK.acquire(blocking=False):
                messages.warning(request, 'هناك عملية إرسال جارية؛ انتظر حتى تنتهي.')
                return redirect('admin_panel')
            key = 'wa-preview-used:' + data['nonce']
            try:
                if not cache.add(key, 'used', timeout=1800):
                    _WHATSAPP_SEND_LOCK.release()
                    messages.warning(request, 'سبق تأكيد هذه المعاينة؛ أنشئ معاينة جديدة.')
                    return redirect('admin_panel')
                threading.Thread(target=_queue_whatsapp_absent_messages,
                                 args=(day, circle, data['message'], sorted(selected),
                                       {str(pk): candidates[pk] for pk in selected}),
                                 daemon=True).start()
            except Exception:
                cache.delete(key)
                _WHATSAPP_SEND_LOCK.release()
                raise
            messages.success(request, 'تم تأكيد المستلمين. ستُوقظ خدمة واتساب ثم يبدأ الإرسال بعد دقيقة تقريباً.')
            return redirect('admin_panel')

    context = {
        'circle_form': circle_form,
        'student_form': student_form,
        'course_form': course_form,
        'whatsapp_form': whatsapp_form,
        'viewer_form': viewer_form,
        'viewers': _viewer_users(),
        'circles': cache_utils.circles(),            # من الكاش (مع أعداد الطلاب)
        'students': Student.objects.active().select_related('circle'),
        'withdrawn_count': Student.objects.withdrawn().count(),
        'courses': Course.objects.prefetch_related('teachers', 'students').all(),
        'active_nav': 'admin',
    }
    return render(request, 'halaqat/admin_panel.html', context)


def _viewer_users():
    from django.contrib.auth import get_user_model
    return get_user_model().objects.filter(groups__name=VIEWER_GROUP, is_superuser=False).order_by('username')


@admin_account_required
@require_POST
def delete_viewer(request, pk):
    user = get_object_or_404(_viewer_users(), pk=pk)
    name = user.username
    user.delete()
    messages.success(request, f'تم حذف حساب المشاهد «{name}».')
    _log_admin_action(request, f'🗑 حذف حساب مشاهد: {name}')
    return redirect('admin_panel')


@admin_account_required
def edit_circle(request, pk):
    circle = get_object_or_404(Circle, pk=pk)
    if request.method == 'POST':
        form = CircleForm(request.POST, instance=circle)
        if form.is_valid():
            form.save()
            messages.success(request, 'تم تحديث بيانات الحلقة بنجاح.')
            _log_admin_action(request, f'✏️ تعديل حلقة: {circle.name}')
            return redirect('admin_panel')
    else:
        form = CircleForm(instance=circle)

    context = {
        'form': form,
        'circle': circle,
        'active_nav': 'admin',
    }
    return render(request, 'halaqat/edit_circle.html', context)


@login_required
def edit_student(request, pk):
    student = get_object_or_404(Student, pk=pk)
    is_teacher_account = teacher_of(request.user) is not None
    if is_teacher_account and not can_use_circle(request.user, student.circle_id):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden('ليس لديك صلاحية تعديل بيانات هذا الطالب.')
    form = StudentForm(request.POST if request.method == 'POST' else None, instance=student)
    if is_teacher_account:
        # النقل بين الحلقات صلاحية إدارية، حتى عند التلاعب بطلب النموذج.
        form.fields['circle'].disabled = True
        form.fields['circle'].queryset = Circle.objects.filter(pk=student.circle_id)
    if request.method == 'POST':
        before = [(e['key'], e['number'], e['label']) for e in student.phone_entries()]
        if form.is_valid():
            form.save()
            after = [(e['key'], e['number'], e['label']) for e in student.phone_entries()]
            if before != after:
                before_set, after_set = set(before), set(after)
                removed = '، '.join(f'{n} ({lab or "بلا صفة"})' for key, n, lab in before if (key, n, lab) not in after_set)
                added = '، '.join(f'{n} ({lab or "بلا صفة"})' for key, n, lab in after if (key, n, lab) not in before_set)
                queue_telegram_line(f'📞 {student.name}: حذف/قبل: {removed or "—"} ؛ إضافة/بعد: {added or "—"}',
                                    who=request.user.get_username())
            messages.success(request, 'تم تحديث بيانات الطالب بنجاح.')
            _log_admin_action(request, f'✏️ تعديل طالب: {student.name}')
            return redirect('student_profile', student_id=student.id) if is_teacher_account else redirect('admin_panel')

    context = {
        'form': form,
        'student': student,
        'active_nav': 'admin',
    }
    return render(request, 'halaqat/edit_student.html', context)


@login_required
def student_contacts(request, pk):
    """إدارة كل أرقام الطالب وتأكيد أي تغيير قبل حفظه وتنبيه تلغرام."""
    from django.core import signing
    from django.core.cache import cache
    from django.http import HttpResponseForbidden
    from .whatsapp_utils import wa_number
    import secrets

    student = get_object_or_404(Student.objects.select_related('circle'), pk=pk)
    if teacher_of(request.user) is not None and not can_use_circle(request.user, student.circle_id):
        return HttpResponseForbidden('ليس لديك صلاحية تعديل أرقام هذا الطالب.')

    if request.method == 'POST' and 'preview' in request.POST:
        action = request.POST.get('action', '')
        entries = student.phone_entries()
        entry_map = {e['key']: e for e in entries}
        try:
            data = {'student': student.pk, 'user': request.user.pk, 'action': action,
                    'entries': entries, 'nonce': secrets.token_hex(24)}
            if action == 'add':
                number = (request.POST.get('number') or '').strip()
                label = (request.POST.get('label') or '').strip()
                if len(number) > 20 or len(label) > 40 or not wa_number(number):
                    raise ValueError('أدخل رقماً صحيحاً وصفة لا تزيد عن 40 حرفاً.')
                priority = int(request.POST.get('priority') or len(entries) + 1)
                if not 1 <= priority <= len(entries) + 1:
                    raise ValueError('أولوية الرقم خارج النطاق.')
                if not relation_allowed(label):
                    raise ValueError(PHONE_RELATION_ERROR)
                if any(wa_number(e['number']) == wa_number(number) for e in entries):
                    raise ValueError('هذا الرقم موجود لهذا الطالب بالفعل.')
                data.update(number=number, label=label, priority=priority)
                description = f'إضافة الرقم {number} ({label or "الصفة غير محددة"}) بالأولوية {priority}'
            elif action in ('delete', 'move', 'edit'):
                key = request.POST.get('key', '')
                if key not in entry_map:
                    raise ValueError('الرقم غير موجود أو تغيّر؛ حدّث الصفحة.')
                data['key'] = key
                entry = entry_map[key]
                if action == 'delete':
                    description = f'حذف الرقم {entry["number"]} ({entry["label"] or "الصفة غير محددة"})'
                elif action == 'edit':
                    number = (request.POST.get('number') or '').strip()
                    label = (request.POST.get('label') or '').strip()
                    if len(number) > 20 or len(label) > 40 or not wa_number(number):
                        raise ValueError('أدخل رقماً صحيحاً وصفة لا تزيد عن 40 حرفاً.')
                    if not relation_allowed(label, entry['label']):
                        raise ValueError(PHONE_RELATION_ERROR)
                    if any(e['key'] != key and wa_number(e['number']) == wa_number(number) for e in entries):
                        raise ValueError('هذا الرقم موجود لهذا الطالب بالفعل.')
                    data.update(number=number, label=label)
                    description = f'تعديل {entry["number"]} ({entry["label"] or "الصفة غير محددة"}) إلى {number} ({label or "الصفة غير محددة"})'
                else:
                    priority = int(request.POST.get('priority') or '')
                    if not 1 <= priority <= len(entries):
                        raise ValueError('أولوية الرقم خارج النطاق.')
                    data['priority'] = priority
                    description = f'تغيير أولوية الرقم {entry["number"]} إلى {priority}'
            else:
                raise ValueError('عملية غير معروفة.')
        except (ValueError, TypeError) as exc:
            messages.error(request, str(exc))
            return redirect('student_contacts', pk=pk)
        return render(request, 'halaqat/contact_confirm.html', {
            'student': student, 'description': description,
            'token': signing.dumps(data, salt='student-contact-change', compress=True),
        })

    if request.method == 'POST' and 'confirm' in request.POST:
        try:
            data = signing.loads(request.POST.get('token', ''), salt='student-contact-change', max_age=1800)
            if data['student'] != pk or data['user'] != request.user.pk:
                raise ValueError('التأكيد غير صالح.')
            with transaction.atomic():
                student = Student.objects.select_for_update().get(pk=pk)
                if teacher_of(request.user) is not None and not can_use_circle(request.user, student.circle_id):
                    raise ValueError('لم تعد تملك صلاحية تعديل أرقام الطالب.')
                entries = student.phone_entries()
                if entries != data['entries']:
                    raise ValueError('تغيّرت الأرقام منذ المعاينة؛ أعد العملية.')
                cache_key = 'contact-change:' + data['nonce']
                if not cache.add(cache_key, 'used', timeout=1800):
                    raise ValueError('سبق تأكيد هذه العملية.')
                keys = [e['key'] for e in entries]
                action = data['action']
                if action == 'add':
                    extra = StudentExtraPhone.objects.create(student=student, number=data['number'], label=data['label'])
                    key = f'extra:{extra.pk}'
                    keys.insert(data['priority'] - 1, key)
                    detail = f'إضافة {extra.number} ({extra.label or "الصفة غير محددة"}) بأولوية {data["priority"]}'
                    changed_fields = []
                elif action == 'delete':
                    key = data['key']
                    entry = next(e for e in entries if e['key'] == key)
                    keys.remove(key)
                    changed_fields = []
                    if key.startswith('extra:'):
                        deleted, _ = StudentExtraPhone.objects.filter(student=student, pk=int(key[6:])).delete()
                        if not deleted:
                            raise ValueError('الرقم لم يعد موجوداً.')
                    else:
                        number_field, label_field = {'primary': ('phone', 'phone_label'),
                            'alt1': ('phone_alt1', 'phone_alt1_label'),
                            'alt2': ('phone_alt2', 'phone_alt2_label')}[key]
                        setattr(student, number_field, '')
                        setattr(student, label_field, '')
                        changed_fields = [number_field, label_field]
                    detail = f'حذف {entry["number"]} ({entry["label"] or "الصفة غير محددة"})'
                elif action == 'edit':
                    key = data['key']
                    entry = next(e for e in entries if e['key'] == key)
                    if key.startswith('extra:'):
                        updated = StudentExtraPhone.objects.filter(student=student, pk=int(key[6:])).update(number=data['number'], label=data['label'])
                        if not updated:
                            raise ValueError('الرقم لم يعد موجوداً.')
                        changed_fields = []
                    else:
                        number_field, label_field = {'primary': ('phone', 'phone_label'),
                            'alt1': ('phone_alt1', 'phone_alt1_label'),
                            'alt2': ('phone_alt2', 'phone_alt2_label')}[key]
                        setattr(student, number_field, data['number'])
                        setattr(student, label_field, data['label'])
                        changed_fields = [number_field, label_field]
                    detail = f'تعديل {entry["number"]} ({entry["label"] or "الصفة غير محددة"}) إلى {data["number"]} ({data["label"] or "الصفة غير محددة"})'
                elif action == 'move':
                    key = data['key']
                    entry = next(e for e in entries if e['key'] == key)
                    keys.remove(key)
                    keys.insert(data['priority'] - 1, key)
                    detail = f'تغيير أولوية {entry["number"]} إلى {data["priority"]}'
                    changed_fields = []
                else:
                    raise ValueError('عملية غير معروفة.')
                student.phone_order = keys
                student.save(update_fields=changed_fields + ['phone_order', 'updated_at'])
                name, who = student.name, request.user.get_username()
                transaction.on_commit(lambda: queue_telegram_line(f'📞 {name}: {detail}', who=who))
            messages.success(request, 'حُفظ التغيير. سيُرسل إشعار تلغرام إذا كانت الخدمة مهيأة.')
            return redirect('student_contacts', pk=pk)
        except (signing.BadSignature, ValueError, TypeError, KeyError, StopIteration, Student.DoesNotExist):
            messages.error(request, 'تعذر التأكيد أو تغيرت بيانات الطالب؛ أعد العملية.')
            return redirect('student_contacts', pk=pk)

    if request.method == 'POST':
        return HttpResponse('طلب غير صالح', status=400)
    return render(request, 'halaqat/student_contacts.html', {'student': student, 'entries': student.phone_entries(),
                                                           'relations': PHONE_RELATIONS})


@admin_account_required
@require_POST
def delete_circle(request, pk):
    circle = get_object_or_404(Circle, pk=pk)
    name = circle.name
    # الطلاب لا يُحذفون مع الحلقة (SET_NULL): يصبحون «بلا حلقة» ويظهرون في الحاوية
    # الفارغة بلوحة الفرز، فيمكن إعادة توزيعهم أو فصلهم صراحةً.
    moved = circle.students.update(circle=None)
    circle.delete()
    msg = f'تم حذف حلقة «{name}».'
    if moved:
        msg += f' طلابها ({moved}) لم يُحذفوا — صاروا بلا حلقة في الحاوية الفارغة.'
    messages.success(request, msg)
    _log_admin_action(request, f'🗑 حذف حلقة: {name} (طلابها {moved} بلا حلقة، سجلاتهم محفوظة)')
    return redirect('admin_panel')


@admin_account_required
@require_POST
def delete_student(request, pk):
    student = get_object_or_404(Student, pk=pk)
    name = student.name
    student.withdraw()  # فصل لا حذف — السجل والحضور محفوظان
    messages.success(request, f'تم فصل الطالب «{name}» — سجله محفوظ ويمكن إعادته من صفحة المفصولين.')
    _log_admin_action(request, f'🚪 فصل طالب: {name}')
    return redirect('admin_panel')


def _pk_or_none(value):
    """معرّف رقمي من مُدخل الطلب، أو None إن لم يكن رقماً صحيحاً (بدل ValueError ← خطأ 500)."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_date_param(request, param='date'):
    date_str = request.GET.get(param)
    if date_str:
        try:
            return datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            pass
    return timezone.localdate()


def _log_admin_action(request, text):
    """
    سجل عملية (إضافة/حذف/تعديل) من لوحة التحكم — يُجمَّع مع بقية العمليات وتُرسل رسالة
    واحدة مختصرة كل دقيقتين (تقليل الطلبات والكلام: السطر فقط + من قام به).
    """
    if not getattr(settings, 'TELEGRAM_LOG_ADMIN_ACTIONS', False):
        return
    who = request.user.get_username() if request.user.is_authenticated else 'غير معروف'
    queue_telegram_line(text, who=who)


@login_required
def absentees_list(request):
    """عرض الطلاب الغائبين (وقسم للطلاب المسجَّلين إذن) في تاريخ محدد، مع إمكانية تعديل الحالة مباشرة."""
    context = _absentees_data(request.user, _parse_date_param(request), _pk_or_none(request.GET.get('circle')))
    context['active_nav'] = 'absentees'
    return render(request, 'halaqat/absentees.html', context)


def _absentees_data(user, selected_date, circle_id):
    """بيانات صفحة الغائبين (مشتركة بين الصفحة والواجهة البرمجية)، مقيَّدة بحلقات المستخدم."""
    allowed_ids = [c['id'] for c in scoped_circles(user, cache_utils.circles())]

    # استعلام واحد لحالات الغياب/الإذن/التأخر معاً (بدل ثلاثة)، ثم تُجمَّع في الذاكرة.
    records_qs = Attendance.objects.filter(
        date=selected_date, status__in=('absent', 'excused', 'late'), student__circle_id__in=allowed_ids,
        student__withdrawn_at__isnull=True, student__parked_at__isnull=True,
        student__waiting_since__isnull=True,
    ).select_related('student', 'student__circle').order_by('student__circle__name', 'student__name')
    if circle_id:
        records_qs = records_qs.filter(student__circle_id=circle_id)
    by_status = {'absent': [], 'excused': [], 'late': []}
    circle_students = {}                    # circle.id -> (circle, {student ids}) لحساب السجل مرة واحدة لكل حلقة
    for record in records_qs:
        by_status[record.status].append(record)
        entry = circle_students.setdefault(record.student.circle_id, (record.student.circle, set()))
        entry[1].add(record.student_id)

    # سجل آخر الأسابيع لكل الحلقات: استعلامان إجمالاً
    histories = _attendance_history_by_circle(
        {cid: sorted(ids) for cid, (circle, ids) in circle_students.items()}, selected_date)
    # غيابات آخر 7 و30 يوماً لكل الطلاب باستعلام تجميعي واحد (بدل استعلامين لكل طالب)
    absence_counts = _absence_counts(
        {sid for _, ids in circle_students.values() for sid in ids}, selected_date)

    def build_groups(status):
        records = by_status[status]
        groups = {}
        for record in records:
            groups.setdefault(record.student.circle, []).append(record.student)

        grouped = []
        for circle, students in groups.items():
            history = histories.get(circle.id, {})
            rows = []
            for student in students:
                week, month = absence_counts.get(student.id, (0, 0))
                rows.append({
                    'student': student,
                    'history': history.get(student.id),
                    'status': status,
                    'week_absences': week,
                    'month_absences': month,
                })
            grouped.append({'circle': circle, 'rows': rows})
        return grouped, len(records)

    grouped_absentees, total_absent = build_groups('absent')
    grouped_excused, total_excused = build_groups('excused')
    grouped_late, total_late = build_groups('late')

    context = {
        'selected_date': selected_date,
        'grouped_absentees': grouped_absentees,
        'grouped_excused': grouped_excused,
        'grouped_late': grouped_late,
        'total_absent': total_absent,
        'total_excused': total_excused,
        'total_late': total_late,
        'circles': Circle.objects.filter(pk__in=allowed_ids),
        'selected_circle_id': circle_id,
    }
    return context


def _own_circle_ids(user):
    """معرّفات حلقات حساب الأستاذ، أو None لمن يرى الجميع (المدير والمشاهد)."""
    if teacher_of(user) is None:
        return None
    return {c['id'] for c in scoped_circles(user, cache_utils.circles())}


def _own_courses(user, courses):
    teacher = teacher_of(user)
    return courses if teacher is None else courses.filter(teachers=teacher)


@login_required
def search_students(request):
    """بحث عن طالب بالاسم، يعيد اسمه واسم حلقته (من فهرس الكاش، بلا استعلام)."""
    query = request.GET.get('q', '').strip()
    results = []
    if query:
        nq = _norm_ar(query)
        words = nq.split(' ')
        hits = []
        allowed = _own_circle_ids(request.user)
        for sid, name, circle_id, circle_name in cache_utils.students_index()['rows']:
            if allowed is not None and circle_id not in allowed:
                continue
            n = _norm_ar(name)
            if all(w in n for w in words):
                hits.append((not n.startswith(nq), name, sid, circle_id, circle_name))
        hits.sort()
        results = [{'id': sid, 'name': name, 'circle_id': cid, 'circle_name': cname}
                   for _, name, sid, cid, cname in hits[:15]]
    return JsonResponse({'results': results})


@login_required
def students_index(request):
    """
    قائمة كل الطلاب (معرّف، اسم، حلقة) ليُخزّنها المتصفح محلياً (localStorage)
    فيتم البحث بالكامل داخل المتصفح بدل إرسال طلب للسيرفر مع كل حرف.
    ?v=<نسخة> : إن طابقت النسخة الحالية يُعاد {"same": true} فقط لتوفير البيانات.
    تُقرأ القائمة من كاش الذاكرة (لا استعلام لقاعدة البيانات)، وتُبطَل عند أي تعديل على الطلاب.
    """
    data = cache_utils.students_index()
    version = data['v']
    allowed = _own_circle_ids(request.user)
    if allowed is not None:       # النسخة تتغيّر بتغيّر حلقاته، فيُستبدل الفهرس المحفوظ على الجهاز
        version += '-' + '.'.join(map(str, sorted(allowed)))
    if request.GET.get('v') == version:
        return JsonResponse({'same': True, 'v': version})
    # صفوف إضافية للعرض المحلي (آخر صفحة مسمّعة وتاريخ الميلاد) — بلا أي طلب للسيرفر لاحقاً
    extra = {r[0]: r[4:] for r in cache_utils.students_search_rows()}
    rows = []
    for sid, name, cid, cname in data['rows']:
        if allowed is not None and cid not in allowed:
            continue
        page, birth, last_on = extra.get(sid, (None, None, None))
        rows.append([sid, name, cid, cname, page, birth, last_on])
    payload = json.dumps(rows, ensure_ascii=False, separators=(',', ':'))
    resp = HttpResponse(
        '{"v":"%s","students":%s}' % (version, payload),
        content_type='application/json; charset=utf-8',
    )
    resp['Cache-Control'] = 'private, no-cache'
    return resp


# ============================================================
#  جرد معلومات الطالب / الأستاذ (بيانات + سجل حضور تفصيلي)
# ============================================================

def _student_month_grid(student, days=28):
    """
    آخر `days` يوماً (4 أسابيع) تنتهي باليوم الحالي.
    تُرجَع **أيام الحضور الفعلية فقط** (مسجَّلة بحالة) مع اسم اليوم والتاريخ،
    لأن تصدير الصورة يعرض الأيام المسجَّلة فقط لا الشبكة الفارغة.
    ويُضاف لكل يوم: صفحات التسميع والأسابير المسجَّلة فيه.
    """
    from datetime import timedelta
    from collections import defaultdict

    today = timezone.localdate()
    start = today - timedelta(days=days - 1)

    records = list(Attendance.objects.filter(student=student, date__gte=start, date__lte=today)
                   .order_by('date'))
    by_date = {r.date: r.status for r in records}

    # صفحات التسميع لكل يوم (مجموع نطاق الصفحات)
    pages_by_date = defaultdict(int)
    for rec in Recitation.objects.filter(student=student, date__gte=start, date__lte=today).exclude(partner_role='listener'):
        pages_by_date[rec.date] += rec.page_amount or 0
    # أسابير كل يوم
    sabr_by_date = dict(Sabr.objects.filter(student=student, date__gte=start, date__lte=today)
                        .values('date').annotate(n=Count('id')).values_list('date', 'n'))

    WEEKDAYS = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']
    cells = []
    counts = {'present': 0, 'late': 0, 'absent': 0, 'excused': 0}
    for d in sorted(by_date):
        status = by_date[d]
        counts[status] = counts.get(status, 0) + 1
        cells.append({
            'date': d,
            'day': d.day,
            'weekday': WEEKDAYS[d.weekday()],
            'status': status,
            'is_today': d == today,
            'pages': pages_by_date.get(d, 0),
            'sabr': sabr_by_date.get(d, 0),
        })

    # ── تدرّج لون الطالب حسب حضور الشهر الماضي (أصفر ← أحمر) ──
    grade = _attendance_color_grade(student, today)
    return {
        'cells': cells,
        'counts': counts,
        'noted': len(cells),
        'total': days,
        'start': start,
        'end': today,
        'grade': grade,
    }


def _attendance_color_grade(student, today=None, days=30):
    """
    تدرّج لون الطالب حسب نسبة حضوره في آخر شهر (30 يوماً):

      • «جديد» — لا يملك أي سجل حضور **قبل** بداية الشهر (أي قبل شهر من الآن).
        (لون نقطة مميّز: بنفسجي) — لا يُحسب له تدرّج.
      • وإلا فالنسبة = (حاضر + متأخر) ÷ (المسجَّل − بإذن):
          100–60%  → أصفر (سليم)
          60–40%   → برتقالي
          40–20%   → برتقالي غامق
          20–0%    → أحمر
    يعيد قاموساً: {grade, rate, label, color, is_new, sessions, attended}
    """
    from datetime import timedelta
    today = today or timezone.localdate()
    start = today - timedelta(days=days - 1)
    joined = getattr(student, 'created_at', None) or getattr(student, 'joined_at', None)
    qs = Attendance.objects.filter(student=student, date__gte=start, date__lte=today)
    agg = qs.values('status').annotate(n=Count('id'))
    tally = {row['status']: row['n'] for row in agg}
    attended = tally.get('present', 0) + tally.get('late', 0)
    excused = tally.get('excused', 0)
    sessions = sum(tally.values())
    counted = sessions - excused

    # «جديد» = لا يملك أي سجل **قبل** بداية الشهر (لا يُنظر إلى تاريخ انضمامه).
    has_old = Attendance.objects.filter(student=student, date__lt=start).exists()
    is_new = not has_old

    if is_new:
        return {'grade': 'new', 'rate': None, 'label': 'جديد', 'color': '#7A5AA8',
                'is_new': True, 'sessions': sessions, 'attended': attended}

    if excused and not counted:
        return {'grade': 'excused', 'rate': None, 'label': 'بإذن', 'color': '#7D7468',
                'is_new': False, 'sessions': sessions, 'attended': attended}

    rate = round(attended * 100 / counted) if counted else 0
    if rate >= 60:
        grade, label, color = 'yellow', 'منتظم', '#E0B33A'
    elif rate >= 40:
        grade, label, color = 'orange', 'متوسّط', '#E08C33'
    elif rate >= 20:
        grade, label, color = 'deep', 'متعثّر', '#D2603A'
    else:
        grade, label, color = 'red', 'خطر', '#C0392B'
    return {'grade': grade, 'rate': rate, 'label': label, 'color': color,
            'is_new': False, 'sessions': sessions, 'attended': attended}


@login_required
def student_profile(request, student_id):
    student = get_object_or_404(Student.objects.select_related('circle', 'circle__teacher'), pk=student_id)
    # الأستاذ يرى طلاب حلقاته فقط (حساب المشاهد يرى كل شيء — عرض فقط)
    if not can_use_student(request.user, student):
        messages.error(request, 'هذا الطالب ليس في حلقاتك.')
        return redirect('recitation_page')

    circle_records = Attendance.objects.filter(student=student).order_by('-date')
    course_records = CourseAttendance.objects.filter(student=student).select_related('course').order_by('-date')

    # سجلاته كلها في استعلام واحد، ومنها تُحسب الإحصاءات والنسب (بدل عشرة استعلامات count منفصلة)
    recs = list(circle_records.values_list('date', 'status'))
    status_counts = collections.Counter(st for _, st in recs)
    stats = {
        'present': status_counts['present'],
        'late': status_counts['late'],
        'excused': status_counts['excused'],
        'absent': status_counts['absent'],
        'total': len(recs),
    }

    paginator = Paginator(circle_records, 30)
    paginator.__dict__['count'] = len(recs)          # العدد معروف: لا استعلام count إضافي
    page_obj = paginator.get_page(request.GET.get('page'))

    # الحضور الشهري: سجلاته هو. وأيام الدوام = أيام حضور طلاب حلقته الحالية،
    # زائد أيام سجّلها هو بنفسه (وإن كانت قبل انتقاله للحلقة) فلا يُظلم بتاريخه.
    session_days = set()
    if student.circle_id:
        session_days |= student.circle.session_days()
    session_days |= {d for d, _ in recs}
    monthly, monthly_total = _monthly_attendance(
        [(None, d, st) for d, st in recs], {(None, d) for d in session_days},
        since=timezone.localtime(student.joined_at).date() if student.joined_at else None)

    sabr = _student_sabr_stats(student)
    context = {
        'monthly': monthly, 'monthly_total': monthly_total,
        'student': student,
        'stats': stats,
        'rate_30': _rate_from_records(recs, 30),
        'rate_90': _rate_from_records(recs, 90),
        'page_obj': page_obj,
        'course_records': course_records,
        'courses': student.courses.all(),
        'month': _student_month_grid(student),
        'last_sabr': sabr['items'][0] if sabr['items'] else None,
        'sabr': sabr,
        'recitation': _student_recitation_stats(student),
        'active_nav': None,
    }
    return render(request, 'halaqat/student_profile.html', context)


def _rate_from_records(recs, days):
    """نفس Student.attendance_rate(days) لكن من قائمة (تاريخ، حالة) محمّلة مسبقاً: بلا استعلام."""
    since = timezone.localdate() - datetime.timedelta(days=days)
    counted = [st for d, st in recs if d >= since and st != 'excused']
    if not counted:
        return None
    return round(sum(1 for st in counted if st in ('present', 'late')) / len(counted) * 100)


def _monthly_attendance(records, expected, since=None):
    """
    حضور كل شهر ميلادي على حدة.
    records: [(مفتاح الجلسة، التاريخ، الحالة)] — expected: {(مفتاح الجلسة، التاريخ)} أيام الدوام الفعلية.
    الأيام التي كان فيها دوام ولم يُسجَّل له فيها شيء تُحسب «لم يُسجَّل» (منذ أول سجل له).
    يعيد (صفوف الأشهر من الأحدث للأقدم، صف المجمل).
    """
    records = list(records)
    if not records:
        return [], None
    first = min(d for _, d, _ in records)
    if since and since < first:
        first = since
    slots = {(k, d) for k, d in expected if d >= first} | {(k, d) for k, d, _ in records}
    months = {}

    def row(m):
        return months.setdefault(m, {**_blank_counts(), 'expected': 0})
    for _, d in slots:
        row(d.replace(day=1))['expected'] += 1
    for _, d, st in records:
        if st in _STAT_KEYS:
            row(d.replace(day=1))[st] += 1

    def finish(c, label, key=''):
        exp = c['expected']
        rec = sum(c[k] for k in _STAT_KEYS)
        base = exp - c['excused']
        out = {'label': label, 'key': key, **c, 'total': rec, 'unrecorded': max(exp - rec, 0),
               'rate': round((c['present'] + c['late']) / base * 100) if base > 0 else None}
        for k in _STAT_KEYS:
            out['pct_' + k] = round(c[k] / exp * 100) if exp else 0
        out['pct_unrecorded'] = round(out['unrecorded'] / exp * 100) if exp else 0
        return out

    rows = [finish(c, f'{_MONTHS_AR[m.month - 1]} {m.year}', m.strftime('%Y-%m'))
            for m, c in sorted(months.items(), reverse=True)]
    tot = {'expected': 0, **_blank_counts()}
    for c in months.values():
        for k in tot:
            tot[k] += c[k]
    return rows, finish(tot, 'المجمل')


def _student_sabr_stats(student):
    """إحصائيات السبر للطالب: العدد، آخر سبر، متوسط المدة بين سبرين، والسجل مع الملاحظات."""
    items = list(student.sabrs.order_by('-date', '-id'))
    dates = sorted({x.date for x in items})
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    today = timezone.localdate()
    since = today - datetime.timedelta(days=90)
    return {
        'items': items,
        'count': len(items),
        'count_90': sum(1 for x in items if x.date >= since),
        'avg_gap': round(sum(gaps) / len(gaps)) if gaps else None,
        'days_since_last': (today - items[0].date).days if items else None,
    }


def _student_recitation_stats(student):
    """ملخص تسميع الطالب: عدد المرات، مجموع الآيات، آخر تسميع، والسجل الأخير."""
    today = timezone.localdate()
    since = today - datetime.timedelta(days=30)
    everything = list(student.recitations.all())        # استعلام واحد (الأحدث أولاً)
    # «المُسرَد له» استمع فقط: يظهر في السجل لكن لا يدخل في عدد مراته ولا آياته ولا صفحاته
    own = [r for r in everything if r.partner_role != 'listener']
    return {
        'items': everything[:30],
        'count': len(own),
        'count_30': sum(1 for r in own if r.date >= since),
        'ayahs': sum(quran.safe_ayah_span(r.from_surah, r.from_ayah, r.to_surah, r.to_ayah) for r in own),
        'pages': _tidy_pages(sum(r.page_amount or 0 for r in own)),
        'days_since_last': (today - own[0].date).days if own else None,
    }


@login_required
def student_quick_stats(request, student_id):
    """جزء HTML صغير (إحصائيات الشهر) يُحمَّل في نافذة منبثقة بدون مغادرة الصفحة."""
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    if not can_use_student(request.user, student):
        return HttpResponse('هذا الطالب ليس في حلقاتك.', status=403)
    return render(request, 'halaqat/_student_month_card.html', {
        'student': student,
        'month': _student_month_grid(student),
        'quick': True,
    })


def _teacher_profile_data(teacher):
    """سجل حضور الأستاذ من كل المصادر (حلقات ودورات وتفقد عام) + إحصاءاته والحضور الشهري."""
    circle_records = list(TeacherAttendance.objects.filter(teacher=teacher).select_related('circle'))
    course_records = list(CourseTeacherAttendance.objects.filter(teacher=teacher).select_related('course'))
    general_records = list(TeacherDailyAttendance.objects.filter(teacher=teacher))

    combined = []
    for r in circle_records:
        combined.append({'date': r.date, 'status': r.status, 'status_display': r.get_status_display(), 'source': f'حلقة {r.circle.name}' if r.circle else 'حلقة محذوفة'})
    for r in course_records:
        combined.append({'date': r.date, 'status': r.status, 'status_display': r.get_status_display(), 'source': f'دورة {r.course.name}'})
    for r in general_records:
        combined.append({'date': r.date, 'status': r.status, 'status_display': r.get_status_display(), 'source': 'تفقد عام'})

    combined.sort(key=lambda r: r['date'], reverse=True)

    stats = {
        'present': sum(1 for r in combined if r['status'] == 'present'),
        'late': sum(1 for r in combined if r['status'] == 'late'),
        'excused': sum(1 for r in combined if r['status'] == 'excused'),
        'absent': sum(1 for r in combined if r['status'] == 'absent'),
        'total': len(combined),
    }

    # الحضور الشهري من كل المصادر. أيام الدوام: أيام تسجيل طلاب حلقاته/دوراته، وأيام التفقد العام
    recs = ([(('c', r.circle_id), r.date, r.status) for r in circle_records]
            + [(('k', r.course_id), r.date, r.status) for r in course_records]
            + [(('g', 0), r.date, r.status) for r in general_records])
    expected = set()
    c_ids = set(teacher.circles.values_list('id', flat=True))      # البديل لا تُحسب عليه بقية الأيام
    k_ids = {r.course_id for r in course_records} | set(teacher.courses.values_list('id', flat=True))
    for cid, d in (Attendance.objects.filter(student__circle_id__in=c_ids)
                   .values_list('student__circle_id', 'date').distinct()):
        expected.add((('c', cid), d))
    for kid, d in CourseAttendance.objects.filter(course_id__in=k_ids).values_list('course_id', 'date').distinct():
        expected.add((('k', kid), d))
    if general_records:
        for d in TeacherDailyAttendance.objects.values_list('date', flat=True).distinct():
            expected.add((('g', 0), d))
    monthly, monthly_total = _monthly_attendance(recs, expected)

    return {'combined': combined, 'stats': stats, 'monthly': monthly, 'monthly_total': monthly_total}


@login_required
def teacher_profile(request, teacher_id):
    own = teacher_of(request.user)
    if own is not None and own.id != teacher_id:
        return HttpResponseForbidden('يطّلع الأستاذ على ملفه فقط.')
    teacher = get_object_or_404(Teacher, pk=teacher_id)
    data = _teacher_profile_data(teacher)
    monthly, monthly_total, stats = data['monthly'], data['monthly_total'], data['stats']
    paginator = Paginator(data['combined'], 30)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'monthly': monthly, 'monthly_total': monthly_total,
        'teacher': teacher,
        'stats': stats,
        'page_obj': page_obj,
        'circles': teacher.circles.all(),
        'courses': teacher.courses.all(),
        'active_nav': None,
    }
    return render(request, 'halaqat/teacher_profile.html', context)


@login_required
def export_attendance_csv(request):
    """تصدير سجل الحضور والغياب ليوم محدد (لكل الحلقات أو حلقة واحدة) كملف CSV."""
    selected_date = _parse_date_param(request)
    circle_id = _pk_or_none(request.GET.get('circle'))

    allowed_ids = [c['id'] for c in scoped_circles(request.user, cache_utils.circles())]
    circles = Circle.objects.select_related('teacher').filter(pk__in=allowed_ids)
    if circle_id:
        circles = circles.filter(pk=circle_id)

    buffer = io.StringIO()
    buffer.write('\ufeff')  # BOM ليقرأ Excel النص العربي بشكل صحيح
    writer = csv.writer(buffer)
    writer.writerow(['الحلقة', 'الأستاذ', 'اسم الطالب', 'التاريخ', 'الحالة'])

    for circle in circles:
        if circle.teacher:
            ta = TeacherAttendance.objects.filter(
                teacher=circle.teacher, circle=circle, date=selected_date
            ).first()
            teacher_status_display = ta.get_status_display() if ta else 'لم يُسجَّل'
            writer.writerow([
                circle.name,
                circle.teacher.name,
                f'{circle.teacher.name} (الأستاذ)',
                selected_date.isoformat(),
                teacher_status_display,
            ])

        existing = {
            a.student_id: a.get_status_display()
            for a in Attendance.objects.filter(student__circle=circle, date=selected_date)
        }
        for student in circle.current_students():      # المفصولون والموقوفون في الحاوية مخفيون من الحضور
            status_display = existing.get(student.id, 'لم يُسجَّل')
            writer.writerow([
                circle.name,
                circle.teacher.name if circle.teacher else '',
                student.name,
                selected_date.isoformat(),
                status_display,
            ])

    filename = f'attendance_{selected_date.isoformat()}.csv'
    response = HttpResponse(buffer.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def export_course_attendance_csv(request):
    """تصدير سجل حضور دورة/درس إضافي ليوم محدد كملف CSV."""
    selected_date = _parse_date_param(request)
    course_id = _pk_or_none(request.GET.get('course'))

    courses = _own_courses(request.user, Course.objects.prefetch_related('teachers', 'students').all())
    if course_id:
        courses = courses.filter(pk=course_id)

    buffer = io.StringIO()
    buffer.write('\ufeff')
    writer = csv.writer(buffer)
    writer.writerow(['الدورة/الدرس', 'الأستاذ', 'اسم الطالب', 'التاريخ', 'الحالة'])

    for course in courses:
        teacher_names = ', '.join([teacher.name for teacher in course.teachers.all()])
        for teacher in course.teachers.all():
            cta = CourseTeacherAttendance.objects.filter(
                teacher=teacher, course=course, date=selected_date
            ).first()
            teacher_status_display = cta.get_status_display() if cta else 'لم يُسجَّل'
            writer.writerow([
                course.name,
                teacher.name,
                f'{teacher.name} (الأستاذ)',
                selected_date.isoformat(),
                teacher_status_display,
            ])

        existing = {
            a.student_id: a.get_status_display()
            for a in CourseAttendance.objects.filter(course=course, date=selected_date)
        }
        for student in course.current_students():
            status_display = existing.get(student.id, 'لم يُسجَّل')
            writer.writerow([
                course.name,
                teacher_names,
                student.name,
                selected_date.isoformat(),
                status_display,
            ])

    filename = f'course_attendance_{selected_date.isoformat()}.csv'
    response = HttpResponse(buffer.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# ============================================================
#  إرسال نسخة احتياطية فورية كاملة إلى تلغرام (Excel)
# ============================================================

@superuser_required
def send_all_data_telegram(request):
    """
    يُولِّد ملف Excel متعدد الأوراق يحوي جميع بيانات المسجد
    (أساتذة، حلقات، طلاب، حضور، دورات) ويرسله فوراً إلى تلغرام.
    للمدير العام فقط، ويسجّل العملية في لوحة التحكم.
    الإرسال إلى تلغرام بطلب POST فقط؛ والتنزيل المباشر ?download=1 (قراءة فقط) يبقى بطلب GET.
    """
    if request.method != 'POST' and not request.GET.get('download'):
        return JsonResponse({'ok': False, 'msg': '❌ الإرسال إلى تلغرام يتم بطلب POST من صفحة المطور.'}, status=405)
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter
    except ImportError:
        messages.error(request, '❌ مكتبة openpyxl غير مثبتة. شغّل: pip install openpyxl')
        return redirect('admin_panel')

    # ---- ثوابت التنسيق ----
    HEADER_FILL = PatternFill(start_color='B17F4A', end_color='B17F4A', fill_type='solid')
    HEADER_FONT = Font(bold=True, color='FFFFFF', name='Arial')
    HEADER_ALIGN = Alignment(horizontal='center', vertical='center', wrap_text=True)

    def _style_sheet(ws, headers, col_widths):
        """يضيف صف العناوين بتنسيق موحّد ويضبط عرض الأعمدة."""
        ws.append(headers)
        for cell in ws[1]:
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = HEADER_ALIGN
        ws.row_dimensions[1].height = 22
        for idx, width in enumerate(col_widths, 1):
            ws.column_dimensions[get_column_letter(idx)].width = width
        ws.freeze_panes = 'A2'   # تجميد صف العناوين عند التمرير
        ws.sheet_view.rightToLeft = True

    wb = openpyxl.Workbook()
    today = timezone.localdate()
    today_str = today.isoformat()

    # ── ورقة 1: الأساتذة ──────────────────────────────────────
    ws_teachers = wb.active
    ws_teachers.title = 'الأساتذة'
    # أعمدة «المعرّف» في آخر كل ورقة تجعل إعادة الاستيراد دقيقة حتى مع تكرار الأسماء
    _style_sheet(ws_teachers, ['م', 'اسم الأستاذ', 'رقم الهاتف', 'المعرّف'], [5, 30, 20, 9])
    for i, t in enumerate(Teacher.objects.order_by('name'), 1):
        ws_teachers.append([i, t.name, t.phone or '—', t.id])

    # ── ورقة 2: الحلقات ───────────────────────────────────────
    ws_circles = wb.create_sheet('الحلقات')
    _style_sheet(ws_circles,
                 ['م', 'اسم الحلقة', 'الأستاذ', 'عدد الطلاب', 'الوصف', 'ترتيب العرض', 'المعرّف', 'معرّف الأستاذ'],
                 [5, 28, 28, 12, 35, 13, 9, 11])
    for i, c in enumerate(Circle.objects.select_related('teacher').order_by('display_order', 'name'), 1):
        ws_circles.append([i, c.name,
                           c.teacher.name if c.teacher else '—',
                           c.student_count, c.description or '—', c.display_order, c.id, c.teacher_id or ''])

    # ── ورقة 3: الطلاب ────────────────────────────────────────
    ws_students = wb.create_sheet('الطلاب')
    _style_sheet(ws_students,
                 ['م', 'اسم الطالب', 'الحلقة', 'رقم الهاتف', 'رقم احتياطي ١', 'رقم احتياطي ٢',
                  'ملاحظات', 'تاريخ الانضمام', 'سنة الميلاد', 'المعرّف', 'معرّف الحلقة',
                  'صفة الرقم الأساسي', 'صفة احتياطي ١', 'صفة احتياطي ٢',
                  'الحالة', 'تاريخ الفصل', 'سبب الفصل', 'في الانتظار منذ', 'في الحاوية منذ'],
                 [5, 30, 28, 18, 16, 16, 32, 15, 15, 9, 11, 22, 22, 22, 16, 26, 28, 26, 26])

    def _state(s):
        if s.withdrawn_at:
            return 'مفصول'
        if s.parked_at:
            return 'في الحاوية'
        return 'قائمة الانتظار' if s.circle_id is None else 'في حلقة'

    def _stamp(value):
        return value.isoformat() if value else ''

    # نسخة احتياطية: **كل** الطلاب (ومنهم المفصولون والمنتظرون) وإلا مسحهم استيراد «الاستبدال»
    for i, s in enumerate(
        Student.objects.select_related('circle')
        .order_by('circle__display_order', 'circle__name', 'name'), 1
    ):
        ws_students.append([i, s.name, s.circle.name if s.circle else '',
                            s.phone or '—', s.phone_alt1 or '—', s.phone_alt2 or '—', s.notes or '—',
                            timezone.localtime(s.joined_at).date().isoformat(),
                            s.birth_date.year if s.birth_date else '—',
                            s.id, s.circle_id, s.phone_label, s.phone_alt1_label, s.phone_alt2_label,
                            _state(s), _stamp(s.withdrawn_at), s.withdrawn_reason,
                            _stamp(s.waiting_since), _stamp(s.parked_at)])

    # نسخة دقيقة لكل الأرقام وترتيب أولويتها، بما فيها الأرقام الإضافية.
    from .contact_excel import write_contacts_sheet
    write_contacts_sheet(wb, Student.objects.select_related('circle').prefetch_related('extra_phones'))

    from .account_links import snapshot
    ws_acc = wb.create_sheet('حسابات الأساتذة')       # الربط فقط، بلا كلمات مرور
    _style_sheet(ws_acc, ['اسم المستخدم', 'معرّف الأستاذ', 'اسم الأستاذ'], [28, 14, 30])
    for link in snapshot():
        ws_acc.append(list(link))

    # ── ورقة 4: سجل حضور الحلقات ─────────────────────────────
    ws_att = wb.create_sheet('حضور الحلقات')
    _style_sheet(ws_att,
                 ['التاريخ', 'الحلقة', 'النوع', 'الاسم', 'الحالة', 'معرّف الشخص', 'معرّف الحلقة'],
                 [14, 28, 10, 30, 10, 11, 11])
    for ta in TeacherAttendance.objects.select_related('teacher', 'circle').order_by('-date', 'circle__name'):
        ws_att.append([ta.date.isoformat(), ta.circle.name if ta.circle else '', 'أستاذ',
                       ta.teacher.name, ta.get_status_display(), ta.teacher_id, ta.circle_id])
    for a in (Attendance.objects.select_related('student', 'student__circle')
              .order_by('-date', 'student__circle__name', 'student__name')):
        a_circle = a.student.circle if a.student_id else None
        ws_att.append([a.date.isoformat(), a_circle.name if a_circle else 'بلا حلقة', 'طالب',
                       a.student.name, a.get_status_display(), a.student_id,
                       a_circle.id if a_circle else ''])

    # ── ورقة 5: الدورات ──────────────────────────────────────
    ws_courses = wb.create_sheet('الدورات')
    _style_sheet(ws_courses,
                 ['م', 'اسم الدورة', 'الأساتذة', 'عدد الطلاب', 'الوصف', 'المعرّف', 'معرّفات الأساتذة', 'معرّفات الطلاب'],
                 [5, 32, 32, 13, 35, 9, 14, 20])
    for i, c in enumerate(Course.objects.prefetch_related('teachers', 'students').order_by('name'), 1):
        teachers_str = '، '.join(t.name for t in c.teachers.all()) or '—'
        ws_courses.append([i, c.name, teachers_str, c.student_count, c.description or '—', c.id,
                           ','.join(str(t.id) for t in c.teachers.all()),
                           ','.join(str(x.id) for x in c.students.all())])

    # ── ورقة 6: سجل حضور الدورات ─────────────────────────────
    ws_catt = wb.create_sheet('حضور الدورات')
    _style_sheet(ws_catt,
                 ['التاريخ', 'الدورة', 'النوع', 'الاسم', 'الحالة', 'معرّف الشخص', 'معرّف الدورة'],
                 [14, 30, 10, 30, 10, 11, 11])
    for cta in CourseTeacherAttendance.objects.select_related('teacher', 'course').order_by('-date', 'course__name'):
        ws_catt.append([cta.date.isoformat(), cta.course.name, 'أستاذ',
                        cta.teacher.name, cta.get_status_display(), cta.teacher_id, cta.course_id])
    for ca in CourseAttendance.objects.select_related('student', 'course').order_by('-date', 'course__name', 'student__name'):
        ws_catt.append([ca.date.isoformat(), ca.course.name, 'طالب',
                        ca.student.name, ca.get_status_display(), ca.student_id, ca.course_id])

    # ── ورقة: التفقد العام للأساتذة ─────────────────────────
    ws_gen = wb.create_sheet('التفقد العام')
    _style_sheet(ws_gen, ['التاريخ', 'اسم الأستاذ', 'الحالة', 'معرّف الأستاذ'], [14, 30, 10, 11])
    for g in TeacherDailyAttendance.objects.select_related('teacher').order_by('-date', 'teacher__name'):
        ws_gen.append([g.date.isoformat(), g.teacher.name, g.get_status_display(), g.teacher_id])

    # ── ورقة 7: السبر ─────────────────────────────────────────
    ws_sabr = wb.create_sheet('السبر')
    _style_sheet(ws_sabr, ['التاريخ', 'اسم الطالب', 'الحلقة', 'التفاصيل والملاحظات', 'معرّف الطالب'], [14, 30, 28, 50, 11])
    for sb in Sabr.objects.select_related('student', 'student__circle').order_by('-date', 'student__name'):
        ws_sabr.append([sb.date.isoformat(), sb.student.name, sb.student.circle.name if sb.student.circle else 'بلا حلقة', sb.notes or '', sb.student_id])

    # ── ورقة 8: التسميع (الأعمدة M و N = أرقام السور لإعادة استيراد دقيقة) ──────────
    ws_rec = wb.create_sheet('التسميع')
    _style_sheet(ws_rec,
                 ['التاريخ', 'اسم الطالب', 'الحلقة', 'النوع', 'من سورة', 'من آية', 'إلى سورة', 'إلى آية',
                  'التقدير', 'ملاحظات', 'معرّف الطالب', 'معرّف الحلقة', 'رقم سورة البداية', 'رقم سورة النهاية',
                  'من صفحة', 'إلى صفحة', 'السورة (وضع السور)', 'طريقة التسميع', 'النقرات', 'الردّات'],
                 [14, 30, 28, 12, 14, 9, 14, 9, 12, 40, 11, 11, 12, 12, 10, 10, 14, 14, 9, 9])
    for r in Recitation.objects.select_related('student', 'student__circle').order_by('-date', 'student__name', 'id'):
        ws_rec.append([r.date.isoformat(), r.student.name,
                       r.student.circle.name if r.student.circle else 'بلا حلقة', r.get_kind_display(),
                       quran.SURAH_NAME.get(r.from_surah, ''), r.from_ayah,
                       quran.SURAH_NAME.get(r.to_surah, ''), r.to_ayah,
                       r.get_grade_display() if r.grade else '', r.notes or '',
                       r.student_id, r.student.circle_id, r.from_surah, r.to_surah,
                       r.from_page, r.to_page, quran.SURAH_NAME.get(r.surah, '') if r.surah else '',
                       r.get_mode_display(), r.naqarat, r.raddat])

    # ── تجميع الملف وإرساله ───────────────────────────────────
    excel_buffer = io.BytesIO()
    wb.save(excel_buffer)
    excel_buffer.seek(0)

    # ملخص في caption التلغرام
    caption = (
        f'📊 بيانات مسجد طه — {today_str}\n'
        f'👥 الطلاب: {Student.objects.count()} | '
        f'📖 الحلقات: {Circle.objects.count()} | '
        f'🎓 الدورات: {Course.objects.count()} | '
        f'👨‍🏫 الأساتذة: {Teacher.objects.count()}'
    )
    export_filename = f'masjid_taha_{today_str}.xlsx'
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    # ?download=1 → تنزيل الملف مباشرة بدل إرساله لتلغرام (يصلح لإعادة استيراده لاحقاً)
    if request.GET.get('download'):
        resp = HttpResponse(
            excel_buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="{export_filename}"'
        return resp

    ok = send_telegram_document_bytes(excel_buffer.getvalue(), export_filename, caption=caption)

    if ok:
        msg = '✅ تم إرسال ملف البيانات الكاملة إلى تلغرام بنجاح.'
        _log_admin_action(request, '📤 إرسال بيانات Excel كاملة إلى تلغرام')
        if is_ajax:
            return JsonResponse({'ok': True, 'msg': msg})
        messages.success(request, msg)
    else:
        msg = '❌ فشل الإرسال إلى تلغرام. تحقق من إعدادات البوت والاتصال بالإنترنت.'
        if is_ajax:
            return JsonResponse({'ok': False, 'msg': msg})
        messages.error(request, msg)

    return redirect('admin_panel')

# ============================================================
#  ترحيل البيانات من SQLite إلى PostgreSQL
# ============================================================

# ترتيب الحذف والاستيراد يحترم علاقات FK:
#   الحذف:   TeacherDailyAttendance → CourseTeacherAttendance → CourseAttendance
#            → Course (تحذف M2M تلقائياً) → TeacherAttendance → Attendance
#            → Student → Circle → Teacher
#   الاستيراد: عكس الترتيب أعلاه تماماً

_SQLITE_TABLES = [
    # (label_ar, table_name, model_class أو None لجداول M2M)
    ('الأساتذة',            'halaqat_teacher',                    Teacher),
    ('الحلقات',             'halaqat_circle',                     Circle),
    ('الطلاب',              'halaqat_student',                    Student),
    ('حضور الطلاب',         'halaqat_attendance',                 Attendance),
    ('حضور الأساتذة',       'halaqat_teacherattendance',          TeacherAttendance),
    ('الدورات',             'halaqat_course',                     Course),
    ('أساتذة الدورات M2M',  'halaqat_course_teachers',            None),
    ('طلاب الدورات M2M',   'halaqat_course_students',            None),
    ('حضور الدورات',        'halaqat_courseattendance',           CourseAttendance),
    ('حضور أساتذة الدورات', 'halaqat_courseteacherattendance',   CourseTeacherAttendance),
    ('التفقد العام',        'halaqat_teacherdailyattendance',     TeacherDailyAttendance),
]


def _sqlite_count(conn, table):
    """إرجاع عدد الصفوف في جدول SQLite (0 إذا لم يوجد)."""
    try:
        return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except Exception:
        return 0


def _sqlite_read(conn, table):
    """
    يقرأ جدول SQLite بأمان ويعيد (مجموعة أسماء الأعمدة المتاحة، قائمة الصفوف).
    يعيد (set(), []) إذا لم يوجد الجدول أو كان فارغاً.
    """
    try:
        cur = conn.execute(f'PRAGMA table_info("{table}")')
        available = {row[1] for row in cur.fetchall()}
        if not available:
            return set(), []
        rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
        return available, rows
    except Exception:
        return set(), []


def _field_default(model_cls, field_name):
    """
    يعيد القيمة الافتراضية لحقل Django — يُستخدم عند غياب العمود في SQLite القديم.
    يرجع None إذا لم يكن للحقل قيمة افتراضية.
    """
    from django.db import models as dj_models
    try:
        field = model_cls._meta.get_field(field_name)
    except Exception:
        return None
    if field.has_default():
        d = field.default
        return d() if callable(d) else d
    # احتياطي حسب نوع الحقل
    if isinstance(field, (dj_models.CharField, dj_models.TextField)):
        return ''
    if isinstance(field, (dj_models.IntegerField, dj_models.SmallIntegerField,
                          dj_models.PositiveIntegerField, dj_models.PositiveSmallIntegerField)):
        return 0
    if isinstance(field, dj_models.BooleanField):
        return False
    return None


def _col(row, col, available, fallback=None):
    """
    يقرأ قيمة عمود من صف SQLite بأمان مع حالتين:
    1. العمود غائب تماماً (أُضيف لاحقاً في PostgreSQL) → يعيد fallback.
    2. العمود موجود لكن قيمته NULL وتوجد قيمة افتراضية → يعيد fallback.
    هذا يمنع خطأ NOT NULL constraint حين تُرك الحقل فارغاً في السجلات القديمة.
    """
    if col not in available:
        return fallback
    val = row[col]
    # إذا كانت القيمة NULL في SQLite والـ fallback ليس None، استخدم الافتراضي
    if val is None and fallback is not None:
        return fallback
    return val


def _reset_pg_sequences():
    """إعادة ضبط تسلسلات auto-increment في PostgreSQL بعد INSERT بـ IDs محددة يدوياً."""
    from django.db import connection as pg_conn
    if 'postgresql' not in pg_conn.settings_dict.get('ENGINE', ''):
        return  # SQLite في بيئة الاختبار — لا حاجة لضبط تسلسلات
    seq_tables = [
        'halaqat_teacher', 'halaqat_circle', 'halaqat_student',
        'halaqat_attendance', 'halaqat_teacherattendance', 'halaqat_course',
        'halaqat_courseattendance', 'halaqat_courseteacherattendance',
        'halaqat_teacherdailyattendance',
    ]
    with pg_conn.cursor() as cur:
        for table in seq_tables:
            cur.execute(f"""
                SELECT setval(
                    pg_get_serial_sequence('{table}', 'id'),
                    COALESCE((SELECT MAX(id) FROM "{table}"), 1)
                )
            """)


@superuser_required
def migrate_sqlite_to_postgres(request):
    """
    GET  → صفحة رفع ملف Excel مع إحصائيات PostgreSQL الحالية.
    POST → قراءة ملف Excel المرفوع وترحيل بياناته إلى PostgreSQL.
    ملف Excel هو نفس النسخة الاحتياطية التي تُرسَل إلى تلغرام (6 أوراق بالأسماء العربية).
    """
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    # ── بناء خريطة عكسية: قيمة display → قيمة DB (من choices الموديل) ──
    _status_map = {
        display: value
        for value, display in Attendance._meta.get_field('status').choices
    }

    def _status(arabic):
        return _status_map.get(str(arabic or '').strip(), 'present')

    def _clean(val):
        """يحوّل '—' أو None أو قيمة فارغة إلى نص فارغ."""
        s = str(val).strip() if val is not None else ''
        return '' if s in ('—', 'None', '') else s

    def _parse_date(val):
        """يعيد date من datetime أو string ISO."""
        from datetime import date as date_cls, datetime as dt_cls
        if isinstance(val, dt_cls):
            return val.date()
        if isinstance(val, date_cls):
            return val
        s = str(val).strip()[:10]
        try:
            return date_cls.fromisoformat(s)
        except ValueError:
            return None

    # ────────────────────────────────────────────────────────
    #  GET: إحصائيات PostgreSQL الحالية + نموذج رفع الملف
    # ────────────────────────────────────────────────────────
    if request.method == 'GET':
        pg_stats = [
            ('الأساتذة',              Teacher.objects.count()),
            ('الحلقات',               Circle.objects.count()),
            ('الطلاب',                Student.objects.count()),
            ('حضور الطلاب',           Attendance.objects.count()),
            ('حضور الأساتذة',         TeacherAttendance.objects.count()),
            ('السبر',                 Sabr.objects.count()),
            ('الدورات',               Course.objects.count()),
            ('حضور الدورات',          CourseAttendance.objects.count()),
            ('حضور أساتذة الدورات',   CourseTeacherAttendance.objects.count()),
        ]
        # أداة الاستيراد صارت تبويبة داخل صفحة المطور
        return redirect(reverse('developer_page') + '#import')

    # ────────────────────────────────────────────────────────
    #  POST: قراءة Excel وترحيل البيانات
    # ────────────────────────────────────────────────────────
    excel_file = request.FILES.get('excel_file')
    if not excel_file:
        err = '❌ لم يتم رفع أي ملف — اختر ملف Excel أولاً.'
        if is_ajax:
            return JsonResponse({'ok': False, 'error': err}, status=400)
        messages.error(request, err)
        return redirect(reverse('developer_page') + '#import')

    try:
        import openpyxl
        wb = openpyxl.load_workbook(excel_file, read_only=True, data_only=True)
    except Exception as exc:
        err = f'❌ تعذّر قراءة ملف Excel: {exc}'
        if is_ajax:
            return JsonResponse({'ok': False, 'error': err}, status=400)
        messages.error(request, err)
        return redirect(reverse('developer_page') + '#import')

    from .excel_import import import_workbook
    mode = 'replace' if request.POST.get('mode') == 'replace' else 'merge'
    mode_label = 'استبدال كامل' if mode == 'replace' else 'دمج'
    try:
        with transaction.atomic():
            results = import_workbook(wb, mode=mode)
    except Exception as exc:
        err = f'❌ فشل الاستيراد — تم التراجع عن كل التغييرات:\n{exc}'
        _log_admin_action(request, f'❌ فشل استيراد Excel ({mode_label}): {exc}')
        if is_ajax:
            return JsonResponse({'ok': False, 'error': str(err)}, status=400)
        messages.error(request, err)
        return redirect(reverse('developer_page') + '#import')

    cache_utils.invalidate_all()           # bulk_create لا يرسل signals → نُبطل الكاش يدوياً
    total = sum(c for _, c in results)
    _log_admin_action(request, f'📥 استيراد Excel ({mode_label}) اكتمل: أُضيف {total} سجل')

    if is_ajax:
        return JsonResponse({'ok': True, 'results': results, 'total': total})

    return render(request, 'halaqat/migrate_sqlite.html', {
        'active_nav': 'developer',
        'migration_done': True,
        'results': results,
        'total': total,
    })


# ============================================================
#  صفحة المطور
# ============================================================

@superuser_required
def developer_page(request):
    """صفحة المطور: تلغرام، Excel، SQLite، الذكاء الاصطناعي، الكاش."""
    pg_stats = _db_counts()
    from .ai_query import DEFAULT_SYSTEM_PROMPT
    ai_cfg = AISettings.load()
    return render(request, 'halaqat/developer.html', {
        'active_nav': 'developer',
        'pg_stats': pg_stats,
        'total_pg': sum(c for _, c in pg_stats),
        'cache_status': cache_utils.status(),
        'ai': ai_cfg,
        'ai_default_prompt': DEFAULT_SYSTEM_PROMPT,
        'ai_env': AISettings.env_status(),          # المفتاح/العنوان/النموذج من متغيّرات البيئة فقط
        'schema': schema_guard.schema_status(),     # حالة الترحيلات/الجداول
        'db_engine': connection.vendor,
    })


@superuser_required
@require_POST
def developer_repair_migrations(request):
    """
    «إصلاح السجل»: يسجّل الترحيلات التي عناصرها (جداول/أعمدة) موجودة فعلاً
    كمطبَّقة في django_migrations دون تنفيذها — يحل خطأ
    «relation "…" already exists» نهائياً.
    """
    try:
        recorded = schema_guard.record_satisfied_migrations()
    except Exception as exc:                       # noqa: BLE001
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': False, 'error': f'تعذّر الإصلاح: {exc}'}, status=400)
        messages.error(request, f'❌ تعذّر إصلاح سجل الترحيلات: {exc}')
        return redirect(reverse('developer_page') + '#schema')
    status = schema_guard.schema_status()
    _log_admin_action(request, f'🩹 إصلاح سجل الترحيلات: {", ".join(recorded) or "لا شيء"}')
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'recorded': recorded, 'schema': status})
    if recorded:
        messages.success(request, f'✅ سُجّلت {len(recorded)} ترحيلاً كمطبَّق (عناصرها موجودة): {", ".join(recorded)}')
    else:
        messages.info(request, 'لا توجد ترحيلات تحتاج إصلاح سجل.')
    return redirect(reverse('developer_page') + '#schema')


@superuser_required
@require_POST
def developer_run_migrations(request):
    """
    يطبّق الترحيلات المعلّقة الآن (بديل فوري عن الانتظار حتى النشر التالي).
    آمن: يستخدم قفل PostgreSQL الاستشاري، ويُرجع ما طُبِّق فعلياً.
    """
    try:
        schema_guard.repair_history()
        try:
            schema_guard.ensure_cache_table()
        except Exception:                          # noqa: BLE001
            pass
        applied = schema_guard.apply_migrations()
    except Exception as exc:                       # noqa: BLE001 — نُبلّغ بدل 500
        detail = str(exc)
        hint = ''
        if 'already exists' in detail.lower():
            hint = (' — الجدول موجود فعلاً والترحيل غير مسجَّل. '
                    'استخدم «🩹 إصلاح السجل» أو نفّذ: python manage.py smart_migrate')
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': False, 'error': f'فشل الترحيل: {detail}{hint}'}, status=400)
        messages.error(request, f'❌ فشل تشغيل الترحيلات: {detail}{hint}')
        return redirect(reverse('developer_page') + '#schema')
    status = schema_guard.schema_status()
    _log_admin_action(request, f'🗂 تشغيل الترحيلات: {", ".join(applied) or "لا شيء معلّق"}')
    payload = {'ok': True, 'applied': applied, 'schema': status}
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse(payload)
    if applied:
        messages.success(request, f'✅ طُبِّقت الترحيلات: {", ".join(applied)}')
    else:
        messages.info(request, 'المخطط محدَّث بالفعل — لا ترحيلات معلّقة.')
    return redirect(reverse('developer_page') + '#schema')


@superuser_required
def developer_sqlite_export(request):
    """ينزّل ملف SQLite يحوي نسخة كاملة من كل بيانات التطبيق (بمفاتيحها الأصلية)."""
    from . import sqlite_transfer
    path = sqlite_transfer.temp_backup_path('sqlite3')
    try:
        counts = sqlite_transfer.export_to_file(path)
        with open(path, 'rb') as fh:
            data = fh.read()
    finally:
        if os.path.exists(path):
            os.remove(path)
    stamp = timezone.localtime().strftime('%Y%m%d_%H%M')
    total = sum(counts.values())
    _log_admin_action(request, f'🗄 تصدير SQLite كامل: {total} سجل')
    resp = HttpResponse(data, content_type='application/vnd.sqlite3')
    resp['Content-Disposition'] = f'attachment; filename="masjid_taha_{stamp}.sqlite3"'
    resp['X-Row-Counts'] = json.dumps(counts, ensure_ascii=False)[:1000]
    return resp


@superuser_required
@require_POST
def developer_sqlite_import(request):
    """يستورد ملف SQLite **باستبدال كامل** لكل البيانات (ذرّياً)، ويُبقي إعدادات الذكاء الاصطناعي."""
    from . import sqlite_transfer
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    upload = request.FILES.get('sqlite_file')
    if not upload:
        err = '❌ لم يتم رفع أي ملف — اختر ملف SQLite أولاً.'
        if is_ajax:
            return JsonResponse({'ok': False, 'error': err}, status=400)
        messages.error(request, err)
        return redirect(reverse('developer_page') + '#sqlite')
    if upload.size > 64 * 1024 * 1024:
        err = '❌ حجم الملف أكبر من 64 ميغابايت.'
        if is_ajax:
            return JsonResponse({'ok': False, 'error': err}, status=400)
        messages.error(request, err)
        return redirect(reverse('developer_page') + '#sqlite')

    path = sqlite_transfer.temp_backup_path('sqlite3')
    try:
        with open(path, 'wb') as fh:
            for chunk in upload.chunks():
                fh.write(chunk)
        force = request.POST.get('force') in ('1', 'true', 'on')
        try:
            counts = sqlite_transfer.import_from_file(path, force=force)
        except ValueError as exc:
            err = str(exc)
            needs_confirm = err.startswith('تحذير')
            if is_ajax:
                return JsonResponse({'ok': False, 'error': err,
                                     'needs_confirm': needs_confirm,
                                     'collateral': sqlite_transfer.cascade_impact(
                                         set(sqlite_transfer._file_tables(path))) if needs_confirm else {}},
                                    status=400)
            messages.error(request, ('⚠️ ' if needs_confirm else '❌ ') + err)
            return redirect(reverse('developer_page') + '#sqlite')
        except Exception as exc:                       # noqa: BLE001 — نُبلّغ ونتراجع تلقائياً
            err = f'❌ فشل الاستيراد — تم التراجع عن كل التغييرات: {exc}'
            _log_admin_action(request, f'❌ فشل استيراد SQLite: {exc}')
            if is_ajax:
                return JsonResponse({'ok': False, 'error': err}, status=400)
            messages.error(request, err)
            return redirect(reverse('developer_page') + '#sqlite')
    finally:
        if os.path.exists(path):
            os.remove(path)

    cache_utils.invalidate_all()                      # بيانات جديدة كلياً → أبطِل الكاش
    total = sum(counts.values())
    _log_admin_action(request, f'🗄 استيراد SQLite كامل (استبدال): {total} سجل')
    if is_ajax:
        return JsonResponse({'ok': True, 'results': counts, 'total': total})
    messages.success(request, f'✅ تم استيراد {total} سجلاً من ملف SQLite (استبدال كامل).')
    return redirect(reverse('developer_page') + '#sqlite')


@superuser_required
@require_POST
def developer_fill_defaults(request):
    """
    ملء الخانات الفارغة بقيم افتراضية — دفعة واحدة ذرّية (استعلامات UPDATE محدودة العدد).
    الخانات الفارغة نوعان: نصية فارغة ('' / NULL) وحقول رقمية/تاريخية NULL غير مطلوبة.
    """
    from django.db.models import Q, Value
    from django.db.models.functions import Coalesce
    results = []
    with transaction.atomic():
        # 1) الهواتف والملاحظات والوصف (نصّية)
        text_defaults = [
            (Teacher, 'phone', '-'),
            (Student, 'phone', '-'),
            (Student, 'notes', '-'),
            (Circle, 'description', '-'),
            (Course, 'description', '-'),
        ]
        for model, field, default in text_defaults:
            qs = model.objects.filter(Q(**{f'{field}__isnull': True}) | Q(**{field: ''}))
            n = qs.update(**{field: default})
            if n:
                results.append((f'{model._meta.verbose_name} · {model._meta.get_field(field).verbose_name}', n))

        # 2) تواريخ الميلاد الناقصة: نضع بداية السنة الدراسية الافتراضية (1 يناير من 12 سنة مضت)
        default_birth = timezone.localdate().replace(year=timezone.localdate().year - 12, month=1, day=1)
        n = Student.objects.filter(birth_date__isnull=True).update(birth_date=default_birth)
        if n:
            results.append(('الطلاب · تاريخ الميلاد', n))

        # 3) لا نُسند من لا حلقة له: هو في قائمة الانتظار أو الحاوية، وإسناده قرار الإدارة

        # 4) التسميع: الصفحات الناقصة تُشتق من نطاق الآيات (bulk_update واحد)
        from . import quran
        fixed = []
        for rec in Recitation.objects.filter(Q(from_page__isnull=True) | Q(to_page__isnull=True)) \
                .only('id', 'from_page', 'to_page', 'from_surah', 'from_ayah', 'to_surah', 'to_ayah'):
            try:
                rec.from_page = rec.from_page or quran.page_of(rec.from_surah, rec.from_ayah)
                rec.to_page = rec.to_page or quran.page_of(rec.to_surah, rec.to_ayah)
            except Exception:
                continue
            fixed.append(rec)
        if fixed:
            Recitation.objects.bulk_update(fixed, ['from_page', 'to_page'], batch_size=500)
            results.append(('التسميع · الصفحات', len(fixed)))

        # 5) مسودات التسميع الناقصة (بدون نطاق آيات) تُحذف لأنها غير قابلة للعرض
        n, _ = Recitation.objects.filter(Q(from_surah__isnull=True) | Q(to_surah__isnull=True)).delete()
        if n:
            results.append(('سجلات تسميع ناقصة حُذفت', n))
    cache_utils.invalidate_all()

    total = sum(c for _, c in results)
    _log_admin_action(request, f'🧹 ملء الخانات الفارغة: {total} خانة')
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'results': results, 'total': total})
    if total:
        messages.success(request, f'✅ تم ملء {total} خانة فارغة بقيم افتراضية.')
    else:
        messages.info(request, 'لا توجد خانات فارغة تحتاج ملءً.')
    return redirect(reverse('developer_page') + '#defaults')


@superuser_required
@require_POST
def developer_ai_save(request):
    """
    يحفظ **البرومت فقط** في قاعدة البيانات.
    مفتاح الـ API وعنوانه واسم النموذج لا تُحفظ هنا ولا تُقبل من الواجهة — فهي متغيّرات بيئة.
    """
    cfg = AISettings.load()
    from .ai_query import DEFAULT_SYSTEM_PROMPT
    prompt = (request.POST.get('prompt') or '').strip()
    if request.POST.get('reset_prompt'):
        prompt = DEFAULT_SYSTEM_PROMPT
    cfg.prompt = prompt or DEFAULT_SYSTEM_PROMPT
    cfg.save(update_fields=['prompt', 'updated_at'])
    _log_admin_action(request, '🤖 تعديل برومت المساعد الإحصائي')
    env = AISettings.env_status()
    return JsonResponse({'ok': True, 'has_key': env['has_key'], 'model': env['model'],
                         'base_url': env['base_url'], 'prompt_chars': len(cfg.prompt)})


@superuser_required
@require_POST
def developer_ai_models(request):
    """
    يجلب النماذج المتاحة فعلاً لمفتاحك ويعرضها — لتشخيص خطأ 404
    («عنوان الـ API أو اسم النموذج غير صحيح») واختيار اسم نموذج صحيح.
    """
    cfg = AISettings.load()
    key = cfg.effective_key()
    if not key:
        return JsonResponse({'ok': False, 'error': 'لم يُضبط الذكاء الاصطناعي. أضف في متغيّرات البيئة AI_API_URL (رابط الـ API كاملاً بمفتاحه) أو GEMINI_API_KEY.'}, status=200)
    names, err = ai_query.available_models(cfg.effective_base_url(), key)
    if err and not names:
        return JsonResponse({'ok': False, 'error': f'تعذّر جلب النماذج: {err}'}, status=200)
    current = cfg.effective_model()
    base = cfg.effective_base_url()
    # الاسم المستعار «-latest» يُحلّ إلى أحدث Flash؛ وقائمة Google قد تُدرج نماذج لا يملك مفتاحك صلاحيتها فعلاً
    alias_ok = current.endswith('-latest') and any('flash' in n for n in names)
    return JsonResponse({'ok': True, 'models': names, 'current': current,
                         'current_available': current in names or alias_ok,
                         'in_use': ai_query.resolved_model(base, current),
                         'recommended': ai_query._rank_gemini_models(names)[:3],
                         'endpoint': ai_query._endpoint(base, ai_query.provider_kind(base), current),
                         'base_url': base})


@superuser_required
@require_POST
def developer_ai_test(request):
    """اختبار سريع للاتصال: يرسل سؤالاً بسيطاً ويتحقق من إرجاع مواصفة صالحة."""
    cfg = AISettings.load()
    if not cfg.effective_key():
        return JsonResponse({'ok': False, 'code': 'no_key',
                             'error': 'لم يُضبط مفتاح Gemini. أضف المتغيّر البيئي AI_API_URL (رابط الـ API بمفتاحه) أو GEMINI_API_KEY '
                                      '(من aistudio.google.com/apikey) في إعدادات الخادم ثم أعد التشغيل.'}, status=200)
    circles = cache_utils.circles()
    names = [c['name'] for c in circles]
    today = timezone.localdate()
    try:
        raw = ai_query.ask_llm('من الأكثر غياباً هذا الشهر؟', today, names, cfg.effective_key(),
                               cfg.effective_model(), base_url=cfg.effective_base_url(),
                               prompt=cfg.prompt_for(today, names, ai_query._WEEKDAYS[today.weekday()]),
                               timeout=25)
    except ai_query.AssistantError as e:
        return JsonResponse({'ok': False, 'code': e.code, 'error': e.message}, status=200)
    return JsonResponse({'ok': True,
                         'model': ai_query.resolved_model(cfg.effective_base_url(), cfg.effective_model()),
                         'configured_model': cfg.effective_model(), 'base_url': cfg.effective_base_url(),
                         'spec': ai_query.spec_to_json(raw)[:400]})


@superuser_required
@require_POST
def developer_cache_refresh(request):
    """يمسح كاش الذاكرة ويعيد ملأه فوراً (مفيد بعد تعديل مباشر على قاعدة البيانات من خارج التطبيق)."""
    cache_utils.invalidate_all()
    info = cache_utils.warm_cache(close_connections=False)
    failed = info.get('failed', [])
    return JsonResponse({
        'ok': not failed, 'seconds': info.get('seconds'), 'at': info.get('at'),
        'items': info.get('ok', []), 'failed': failed,
    })


def _db_counts():
    return [
        ('الأساتذة', Teacher.objects.count()),
        ('الحلقات', Circle.objects.count()),
        ('الطلاب', Student.objects.count()),
        ('حضور الطلاب', Attendance.objects.count()),
        ('حضور الأساتذة', TeacherAttendance.objects.count()),
        ('السبر', Sabr.objects.count()),
        ('التسميع', Recitation.objects.count()),
        ('الدورات', Course.objects.count()),
        ('حضور الدورات', CourseAttendance.objects.count()),
        ('حضور أساتذة الدورات', CourseTeacherAttendance.objects.count()),
        ('التفقد العام', TeacherDailyAttendance.objects.count()),
    ]


# ============================================================
#  صفحة الإحصائيات (فلاتر: الشهر / النطاق / الفئة)
# ============================================================

_STAT_KEYS = ('present', 'late', 'absent', 'excused')
_STAT_LABELS = {'present': 'حاضر', 'late': 'تأخر', 'absent': 'غائب', 'excused': 'إذن'}


def _rate(counts):
    """نفس معادلة التطبيق: (حاضر+تأخر) / (حاضر+تأخر+غائب) — الإذن مستبعد."""
    base = counts['present'] + counts['late'] + counts['absent']
    if base == 0:
        return None
    return round((counts['present'] + counts['late']) / base * 100)


def _blank_counts():
    return {k: 0 for k in _STAT_KEYS}


def _with_pcts(c):
    """يضيف لكل حالة نسبتها المئوية من مجموع السجلات (pct_present ...) + المجموع + نسبة الحضور."""
    total = sum(c[k] for k in _STAT_KEYS)
    out = dict(c)
    out['total'] = total
    for k in _STAT_KEYS:
        out['pct_' + k] = round(c[k] / total * 100) if total else 0
    out['rate'] = _rate(c)
    return out


def _bucket_key(d, mode):
    if mode == 'day':
        return d
    if mode == 'week':                       # الأسبوع يبدأ السبت
        return d - datetime.timedelta(days=(d.weekday() + 2) % 7)
    return d.replace(day=1)


_MONTHS_AR = ['يناير', 'فبراير', 'مارس', 'أبريل', 'مايو', 'يونيو',
              'يوليو', 'أغسطس', 'سبتمبر', 'أكتوبر', 'نوفمبر', 'ديسمبر']


def _bucket_label(k, mode):
    if mode == 'day':
        return f'{k.day}/{k.month}'
    if mode == 'week':
        return f'{k.day}/{k.month}'
    return f'{_MONTHS_AR[k.month - 1]} {k.year % 100:02d}'


def _stats_population_base(sources, start, end, student_meta=None):
    """
    الجزء الثقيل من إحصائيات فئة واحدة (طلاب أو كادر): يجمّع سجلات عدة مصادر ضمن الفترة [start, end]
    ويحسب نسب كل فرد (إجمالاً ثم شهراً بشهر). لا يعتمد على الفرز/البحث/الصفحة، لذا يُخزَّن في الكاش
    وتُطبَّق عليه _stats_population_view في كل طلب.
    كل مصدر: dict(qs, label, pid, pname, psub)  — label نص ثابت أو اسم حقل (يبدأ بـ '@').
    كل الأرقام تُعرض كنسب مئوية (إلى جانب العدد) لتكون قابلة للمقارنة.
    """
    from collections import defaultdict
    total = _blank_counts()
    by_source = {}
    by_date = defaultdict(_blank_counts)
    people = {}
    own_dates = defaultdict(lambda: defaultdict(set))   # pid → (رقم المصدر، المجموعة) → تواريخ سجلاته
    group_dates = {}                                    # (رقم المصدر، المجموعة) → أيام الدوام المسجّلة لرفاقه
    first_ever = {}                                     # pid → تاريخ أول سجل له
    p_month = defaultdict(lambda: defaultdict(_blank_counts))   # pid → أول يوم من الشهر → عدّادات الحالات

    for si, src in enumerate(sources):
        qs = src['qs'].filter(date__gte=start, date__lte=end)
        label_is_field = src['label'].startswith('@')
        gfield = src.get('group')
        fields = [src['pid'], src['pname'], src.get('psub') or src['pid'], 'date', 'status',
                  gfield or src['pid']]
        if label_is_field:
            fields.append(src['label'][1:])

        # أيام الدوام الفعلية لكل مجموعة (حلقة/دورة): أي يوم سُجّل فيه حضور لأي فرد منها
        eqs, efield = src.get('expected') or (src['qs'], gfield)
        eqs = eqs.filter(date__gte=start, date__lte=end)
        if efield:
            for g, d in eqs.values_list(efield, 'date').distinct():
                group_dates.setdefault((si, g), set()).add(d)
        else:
            group_dates[(si, None)] = set(eqs.values_list('date', flat=True).distinct())

        # أول سجل للشخص على الإطلاق: الأيام السابقة له لا تُحسب عليه (لم يكن منضماً بعد)
        from django.db.models import Min
        for pid, first in src['qs'].values_list(src['pid']).annotate(f=Min('date')):
            if first and (pid not in first_ever or first < first_ever[pid]):
                first_ever[pid] = first

        for row in qs.values_list(*fields):
            pid, pname, psub, d, status = row[:5]
            if status not in total:
                continue
            own_dates[pid][(si, row[5] if gfield else None)].add(d)
            if label_is_field:
                pre, val = src.get('prefix', ''), str(row[6] or 'محذوفة')
                label = val if val.startswith(pre.strip()) else pre + val   # تجنّب «حلقة حلقة …»
            else:
                label = src['label']
            total[status] += 1
            by_source.setdefault(label, _blank_counts())[status] += 1
            by_date[d][status] += 1
            p = people.setdefault(pid, {'id': pid, 'name': pname, 'sub': psub if src.get('psub') else '',
                                        **_blank_counts()})
            p[status] += 1
            p_month[pid][d.replace(day=1)][status] += 1

    # صفوف المصادر (الأعلى حضوراً أولاً)
    source_rows = [{'label': label, **_with_pcts(c)} for label, c in by_source.items()]
    source_rows.sort(key=lambda r: (-(r['rate'] if r['rate'] is not None else -1), r['label']))

    # الرسم: يومي حتى شهرين، أسبوعي حتى ~8 أشهر، ثم شهري
    span = (end - start).days + 1
    mode = 'day' if span <= 62 else ('week' if span <= 250 else 'month')
    buckets = {}
    if mode == 'day':
        cur = start
        while cur <= end:                  # كل أيام الفترة حتى غير المسجّلة (تظهر فارغة)
            buckets[cur] = _blank_counts()
            cur += datetime.timedelta(days=1)
    for d, c in by_date.items():
        b = buckets.setdefault(_bucket_key(d, mode), _blank_counts())
        for k in _STAT_KEYS:
            b[k] += c[k]
    chart = []
    for k in sorted(buckets):
        c = _with_pcts(buckets[k])
        chart.append({'label': _bucket_label(k, mode), 'date': k.isoformat(),
                      **{x: c[x] for x in _STAT_KEYS}, 'total': c['total'], 'rate': c['rate'],
                      **{'pct_' + x: c['pct_' + x] for x in _STAT_KEYS}})

    # الأشخاص — النسب تُحسب من «أيام الدوام المتوقعة» (كل الأيام التي سُجّل فيها حضور
    # لرفاقه في حلقته/دورته)، لا من سجلاته هو فقط؛ فمن له سجل واحد لا تصبح نسبته 100%.
    # وتُحسب النسبة بالمعادلة نفسها لكل شهر ميلادي على حدة (أعمدة «حسب الأشهر»).
    month_keys = sorted({d.replace(day=1) for d in by_date})
    month_cols = [{'key': k.strftime('%Y-%m'), 'label': f'{_MONTHS_AR[k.month - 1]} {k.year}'}
                  for k in month_keys]
    people_rows = []
    for p in people.values():
        expected = 0
        exclusive_days = set()
        exp_m = defaultdict(int)                  # أيام الدوام المتوقعة لهذا الفرد في كل شهر
        joined = first_ever.get(p['id'], start)
        if student_meta is not None:              # تاريخ انضمام الطالب إن كان أسبق من أول سجل له
            j = student_meta.get(p['id'], {}).get('joined')
            if j and j < joined:
                joined = j
        for (si, g), mine in own_dates[p['id']].items():
            regular = sources[si].get('regular')
            if regular is not None and (p['id'], g) not in regular:
                days = set(mine)                # بديل/سابق: أيامه المسجّلة فقط
            else:
                days = {d for d in group_dates.get((si, g), ()) if d >= joined} | mine
            if sources[si].get('exclusive'):
                exclusive_days |= days          # حلقة واحدة في اليوم (حتى لو انتقل الطالب بين حلقتين)
            else:
                expected += len(days)
                for d in days:
                    exp_m[d.replace(day=1)] += 1
        expected += len(exclusive_days)
        for d in exclusive_days:
            exp_m[d.replace(day=1)] += 1
        recorded = sum(p[k] for k in _STAT_KEYS)
        expected = max(expected, recorded)
        p['total'] = recorded
        p['expected'] = expected
        p['unrecorded'] = expected - recorded
        for k in _STAT_KEYS:
            p['pct_' + k] = round(p[k] / expected * 100) if expected else 0
        p['pct_unrecorded'] = round(p['unrecorded'] / expected * 100) if expected else 0
        base = expected - p['excused']          # الإذن مستبعد، وغير المسجّل يُحتسب عدم حضور
        p['rate'] = round((p['present'] + p['late']) / base * 100) if base > 0 else None

        # تفصيل كل شهر: نفس معادلة النسبة الكاملة لكن على أيام ذلك الشهر فقط (None = لا أيام له فيه)
        pm = p_month.get(p['id'], {})
        cells, mrate = [], {}
        for mk, col in zip(month_keys, month_cols):
            c = pm.get(mk)
            rec_m = sum(c[k] for k in _STAT_KEYS) if c else 0
            exp = max(exp_m.get(mk, 0), rec_m)
            if exp == 0:
                cells.append(None)
                mrate[col['key']] = None
                continue
            cc = c or _blank_counts()
            base_m = exp - cc['excused']
            rate_m = round((cc['present'] + cc['late']) / base_m * 100) if base_m > 0 else None
            cells.append({'rate': rate_m, 'recorded': rec_m, 'expected': exp, 'unrecorded': exp - rec_m,
                          'present': cc['present'], 'late': cc['late'],
                          'absent': cc['absent'], 'excused': cc['excused']})
            mrate[col['key']] = rate_m
        p['months'] = cells
        p['mrate'] = mrate

        if student_meta is not None:
            meta = student_meta.get(p['id'], {})
            p['age'] = meta.get('age')
            p['circle_order'] = meta.get('circle_order', 9999)
            p['sabr'] = meta.get('sabr', 0)
        people_rows.append(p)

    # المقارنة بالرفاق: متوسط نسبة حضور المجموعة (حلقة الطالب / كل الكادر)، الفرق عنه، والترتيب
    peers = defaultdict(list)
    for p in people_rows:
        if p['rate'] is not None:
            peers[p['sub']].append(p['rate'])
    for p in people_rows:
        rates = peers.get(p['sub'], [])
        if p['rate'] is None or not rates:
            p['peer_avg'] = p['diff'] = p['rank'] = None
            p['peer_n'] = len(rates)
            continue
        p['peer_avg'] = round(sum(rates) / len(rates))
        p['diff'] = p['rate'] - p['peer_avg']
        p['rank'] = 1 + sum(1 for r in rates if r > p['rate'])
        p['peer_n'] = len(rates)

    # «متوسط الكل»: متوسط نسب الأفراد (الإجمالية ولكل شهر) — يظهر أسفل جدول «حسب الأشهر»
    def _avg(vals):
        vals = [v for v in vals if v is not None]
        return round(sum(vals) / len(vals)) if vals else None
    people_avg = {
        'rate': _avg(p['rate'] for p in people_rows),
        'months': [_avg(p['months'][i]['rate'] if p['months'][i] else None for p in people_rows)
                   for i in range(len(month_cols))],
    }

    # التفصيل الشهري: نسب كل شهر على حدة + المجمل + متوسط الأشهر
    months = {}
    for d, c in by_date.items():
        m = months.setdefault(d.replace(day=1), _blank_counts())
        for k in _STAT_KEYS:
            m[k] += c[k]
    monthly = [{'label': f'{_MONTHS_AR[k.month - 1]} {k.year}', 'key': k.strftime('%Y-%m'), **_with_pcts(v)}
               for k, v in sorted(months.items())]
    rated = [m for m in monthly if m['rate'] is not None]
    monthly_avg = None
    if monthly:
        monthly_avg = {
            'rate': round(sum(m['rate'] for m in rated) / len(rated)) if rated else None,
            **{'pct_' + k: round(sum(m['pct_' + k] for m in monthly) / len(monthly)) for k in _STAT_KEYS},
            'total': round(sum(m['total'] for m in monthly) / len(monthly)),
        }

    return {
        'monthly': monthly,
        'monthly_avg': monthly_avg,
        **_with_pcts(total),
        'counts': total,
        'sources': source_rows,
        'chart': chart,
        'chart_mode': mode,
        'session_days': len(by_date),
        'month_cols': month_cols,
        'people_avg': people_avg,
        'people_rows': people_rows,
    }


_STATS_BASE_SORTS = ('absence', 'rate', 'circle', 'age', 'name', 'diff', 'unrecorded')   # خيارات قائمة الترتيب
_STATS_COLUMN_SORTS = ('sabr', 'present', 'late', 'excused')                             # فرز بأعمدة الجدول
_MONTH_SORT_RE = re.compile(r'^m_\d{4}-\d{2}$')                                           # فرز بعمود شهر: m_2026-09


def _stats_population_view(base, sort='absence', top_limit=None, page_size=None, page=1, q='', sort_dir=None):
    """يطبّق الفرز والبحث والتقسيم لصفحات على ناتج _stats_population_base (خفيف، يُنفَّذ لكل طلب)."""
    people_rows = base['people_rows']

    # الفرز: (دالة القيمة، الاتجاه الافتراضي) — القيم الفارغة دائماً في الآخر
    sort_keys = {
        'absence': (lambda p: p['pct_absent'], 'desc'),
        'rate': (lambda p: p['rate'], 'desc'),
        'name': (lambda p: p['name'], 'asc'),
        'age': (lambda p: p.get('age'), 'asc'),
        'circle': (lambda p: (p.get('circle_order', 9999), p['sub']), 'asc'),
        'sabr': (lambda p: p.get('sabr', 0), 'desc'),
        'present': (lambda p: p['pct_present'], 'desc'),
        'late': (lambda p: p['pct_late'], 'desc'),
        'excused': (lambda p: p['pct_excused'], 'desc'),
        'unrecorded': (lambda p: p['pct_unrecorded'], 'desc'),
        'diff': (lambda p: p['diff'], 'desc'),
    }
    if _MONTH_SORT_RE.match(sort or ''):
        month_key = sort[2:]
        keyf, default_dir = (lambda p: p['mrate'].get(month_key)), 'desc'
    else:
        keyf, default_dir = sort_keys.get(sort, sort_keys['absence'])
    direction = sort_dir if sort_dir in ('asc', 'desc') else default_dir
    rows = sorted(people_rows, key=lambda p: p['name'])
    with_val = [p for p in rows if keyf(p) is not None]
    without = [p for p in rows if keyf(p) is None]
    with_val.sort(key=keyf, reverse=(direction == 'desc'))
    rows = with_val + without

    # فلترة بالاسم/الحلقة + تقسيم لصفحات (لتخفيف حجم الصفحة وسرعة التحميل)
    filtered = rows
    if q:
        nq = _norm_ar(q)
        filtered = [p for p in rows if nq in _norm_ar(p['name'] + ' ' + (p['sub'] or ''))]
    pages = 1
    if page_size:
        pages = max(1, -(-len(filtered) // page_size))
        page = min(max(1, page), pages)
        shown = filtered[(page - 1) * page_size: page * page_size]
    else:
        shown = filtered[:top_limit] if top_limit else filtered

    out = {k: v for k, v in base.items() if k != 'people_rows'}
    out.update({
        'page': page if page_size else 1,
        'pages': pages,
        'page_range': list(range(1, pages + 1)),
        'people_filtered': len(filtered),
        'sort_dir': direction,
        'people': shown,
        'people_total': len(rows),
        'people_truncated': bool(top_limit and len(rows) > top_limit),
    })
    return out


def _stats_population(sources, start, end, top_limit=None, sort='absence', student_meta=None,
                      page_size=None, page=1, q='', sort_dir=None):
    """الحساب الكامل في خطوة واحدة (بدون كاش): base ثم view."""
    base = _stats_population_base(sources, start, end, student_meta=student_meta)
    return _stats_population_view(base, sort=sort, top_limit=top_limit, page_size=page_size,
                                  page=page, q=q, sort_dir=sort_dir)


def _norm_ar(s):
    import re
    s = re.sub('[\u064B-\u0652\u0670\u0640]', '', str(s or ''))
    for a, b in (('أ', 'ا'), ('إ', 'ا'), ('آ', 'ا'), ('ى', 'ي'), ('ة', 'ه'), ('ؤ', 'و'), ('ئ', 'ي')):
        s = s.replace(a, b)
    return ' '.join(s.split()).lower()


def _birth_from_input(raw):
    """
    سنة الميلاد من إدخال المستخدم ⇒ تاريخ (1 يناير).
    يقبل سنة فقط («2013»)، أو تاريخاً كاملاً من عميل قديم فيأخذ سنته.
    يعيد None إن كان الإدخال فارغاً، ويرفع ValueError إن كان غير صالح.
    """
    raw = (raw or '').strip()
    if not raw:
        return None
    if re.fullmatch(r'\d{4}', raw):
        year = int(raw)
    else:
        d = _parse_iso(raw)
        if d is None:
            raise ValueError('سنة الميلاد غير صالحة')
        year = d.year
    this_year = timezone.localdate().year
    if not (1940 <= year <= this_year):
        raise ValueError(f'سنة الميلاد يجب أن تكون بين 1940 و{this_year}')
    return datetime.date(year, 1, 1)


def _parse_iso(s):
    try:
        return datetime.date.fromisoformat((s or '').strip())
    except ValueError:
        return None


def _first_record_date(visible_ids=None):
    from django.db.models import Min
    # سجلات الطلاب تُحسب للمسنَدين لحلقة فقط (المفصول والمنتظر لا يؤثران في المدى الزمني)
    if visible_ids is None:
        sources = [Attendance.objects.filter(student__circle__isnull=False),
                   TeacherAttendance.objects.all(), CourseAttendance.objects.all(),
                   CourseTeacherAttendance.objects.all(), TeacherDailyAttendance.objects.all()]
    else:
        sources = [Attendance.objects.filter(student__circle_id__in=visible_ids),
                   TeacherAttendance.objects.filter(circle_id__in=visible_ids),
                   CourseAttendance.objects.filter(student__circle_id__in=visible_ids)]
    dates = [qs.aggregate(d=Min('date'))['d'] for qs in sources]
    dates = [d for d in dates if d]
    return min(dates) if dates else None


def _stats_context(request, top_limit=None, paginate=False):
    """يقرأ الفلاتر من الطلب ويحسب سياق الإحصائيات (مشترك بين الصفحة وتقرير PDF)."""
    import calendar

    today = timezone.localdate()
    g = request.GET

    # نطاق الحلقة يُحسب قبل الفترة كي لا يكشف أول سجل في حلقات أخرى.
    _tf = teacher_of(getattr(request, 'user', None))
    _all_circles = list(Circle.objects.order_by('display_order', 'name'))
    if _tf is None:
        circles = _all_circles
        visible_ids = None
    else:
        allowed = {c['id'] for c in scoped_circles(request.user, cache_utils.circles())}
        circles = [c for c in _all_circles if c.id in allowed]
        visible_ids = sorted(allowed)

    # ── الفترة: من تاريخ … إلى تاريخ (مع دعم ?month=YYYY-MM القديم) ──
    start, end = _parse_iso(g.get('from')), _parse_iso(g.get('to'))
    if not start and not end and g.get('month'):
        try:
            y, m = (int(x) for x in g['month'].split('-'))
            start = datetime.date(y, m, 1)
            end = start.replace(day=calendar.monthrange(y, m)[1])
        except (ValueError, TypeError):
            pass
    first_record = cache_utils.stats_cached(
        f'first_record:v4:{visible_ids}', lambda: _first_record_date(visible_ids)) or today
    if not start:
        start = first_record                       # افتراضياً: من أول تاريخ مسجّل
    if not end:
        end = today                                # … إلى اليوم
    if start > end:
        start, end = end, start
    start = max(start, first_record)               # ضمن نطاق البيانات المتاحة
    end = min(end, today)
    if start > end:
        start = end

    first_this = today.replace(day=1)
    last_prev = first_this - datetime.timedelta(days=1)
    quick_ranges = [
        ('هذا الشهر', first_this, today),
        ('الشهر الماضي', last_prev.replace(day=1), last_prev),
        ('آخر 30 يوماً', today - datetime.timedelta(days=29), today),
        ('آخر 3 أشهر', today - datetime.timedelta(days=89), today),
        ('هذا العام', today.replace(month=1, day=1), today),
        ('كل الفترة', first_record, today),
    ]
    quick_ranges = [{'label': l, 'from': max(a, first_record).isoformat(), 'to': b.isoformat(),
                     'on': max(a, first_record) == start and b == end}
                    for l, a, b in quick_ranges]

    scope = g.get('scope', 'all')          # 'all' أو رقم حلقة
    who = g.get('who', 'both')             # students | staff | both
    if who not in ('students', 'staff', 'both'):
        who = 'both'
    sort = g.get('sort', 'absence')
    if not (sort in _STATS_BASE_SORTS or sort in _STATS_COLUMN_SORTS or _MONTH_SORT_RE.match(sort)):
        sort = 'absence'
    sort_dir = g.get('dir') if g.get('dir') in ('asc', 'desc') else None

    def _int(v):
        try:
            return int(v) if str(v).strip() != '' else None
        except (TypeError, ValueError):
            return None
    age_min, age_max = _int(g.get('age_min')), _int(g.get('age_max'))
    age_min = None if age_min is None else min(max(age_min, 0), 150)      # قيم ضخمة كانت تُسقط الصفحة (سنة خارج المدى)
    age_max = None if age_max is None else min(max(age_max, 0), 150)

    circle = None
    if scope != 'all':
        try:
            circle = next((c for c in circles if c.id == int(scope)), None)
        except ValueError:
            circle = None
    scope = str(circle.id) if circle else 'all'

    # ── فلتر العمر (على الطلاب فقط) ──
    def _years_ago(n):
        try:
            return today.replace(year=today.year - n)
        except ValueError:                         # 29 فبراير
            return today.replace(year=today.year - n, day=28)
    age_q = {}
    if age_min is not None:
        age_q['student__birth_date__lte'] = _years_ago(age_min)
    if age_max is not None:
        age_q['student__birth_date__gt'] = _years_ago(age_max + 1)

    def _build_bundle():
        """الحساب الثقيل: مصادر السجلات → إحصائيات الطلاب/الكادر/السبر. يُخزَّن في الكاش لكل مجموعة فلاتر."""
        # ── مصادر البيانات حسب النطاق ──
        # الإحصائيات تخصّ **الطلاب المسنَدين لحلقة فعلاً** فقط:
        # المفصولون وقائمة الانتظار والموقوفون في الحاوية الفارغة لا يدخلون أي رقم.
        enrolled = {'student__circle__isnull': False,
                    'student__withdrawn_at__isnull': True,
                    'student__parked_at__isnull': True}
        if visible_ids is not None:
            enrolled['student__circle_id__in'] = visible_ids
        # نطاق سجلات الدورات: لا يشترط وجود حلقة (كالسابق) لكنه يحترم حلقات الأستاذ
        course_enrolled = {k: v for k, v in enrolled.items() if k != 'student__circle__isnull'}
        att_qs = Attendance.objects.filter(**enrolled, **age_q)
        # السجل بلا حلقة الآن: الحلقة تُقرأ من بطاقة الطالب الحالية دائماً.
        # فأيام الدوام المتوقعة لحلقة = أيام سجّل فيها طلابها الحاليون حضوراً — أينما
        # كانوا سابقاً — فلا تُفقد الأرقام القديمة عند النقل ولا تتلوّث حلقة بأيام أخرى.
        circle_days = (Attendance.objects.filter(student__circle=circle, **enrolled) if circle
                       else Attendance.objects.filter(**enrolled))
        student_sources = [dict(qs=att_qs, label='@student__circle__name', prefix='حلقة ',
                                pid='student_id', pname='student__name', psub='student__circle__name',
                                group='student__circle_id',
                                expected=(circle_days, 'student__circle_id'),
                                exclusive=True)]
        # أيام الدوام المتوقعة للأستاذ = أيام حضور طلاب حلقته الحالية (هي مقياس دوام الحلقة).
        staff_qs = (TeacherAttendance.objects.all() if visible_ids is None
                    else TeacherAttendance.objects.filter(circle_id__in=visible_ids))
        staff_sources = [dict(qs=staff_qs, label='@circle__name', prefix='حلقة ',
                              pid='teacher_id', pname='teacher__name',
                              group='circle_id',
                              regular=set(Circle.objects.values_list('teacher_id', 'id')),
                              expected=(circle_days, 'student__circle_id'))]
        if circle:
            student_sources[0]['qs'] = att_qs.filter(student__circle=circle)
            staff_sources[0]['qs'] = TeacherAttendance.objects.filter(circle=circle)
        else:
            student_sources.append(dict(qs=CourseAttendance.objects.filter(**course_enrolled, **age_q), label='@course__name', prefix='دورة ',
                                        pid='student_id', pname='student__name', psub='student__circle__name',
                                        group='course_id', expected=(CourseAttendance.objects.filter(**course_enrolled), 'course_id')))
            # الدورات والتفقد العام غير مرتبطين بحلقة؛ لا يُكشفان لحساب الأستاذ.
            if visible_ids is None:
                staff_sources.append(dict(qs=CourseTeacherAttendance.objects.all(), label='@course__name', prefix='دورة ',
                                          pid='teacher_id', pname='teacher__name',
                                          group='course_id', expected=(CourseAttendance.objects.all(), 'course_id')))
                staff_sources.append(dict(qs=TeacherDailyAttendance.objects.all(), label='التفقد العام',
                                          pid='teacher_id', pname='teacher__name',
                                          expected=(TeacherDailyAttendance.objects.all(), None)))

        student_meta = None
        if who in ('students', 'both'):
            from .models import age_from_birth_date
            order = {c.id: i for i, c in enumerate(circles)}
            from collections import Counter
            sabr_counts = Counter(Sabr.objects.filter(date__gte=start, date__lte=end).values_list('student_id', flat=True))
            student_meta = {
                sid: {'age': age_from_birth_date(bd, today) if bd else None, 'circle_order': order.get(cid, 9999),
                      'sabr': sabr_counts.get(sid, 0),
                      'joined': timezone.localtime(ja).date() if ja else None}
                for sid, bd, cid, ja in (
                    (Student.objects.in_circles() if visible_ids is None else
                     Student.objects.in_circles().filter(circle_id__in=visible_ids))
                        .values_list('id', 'birth_date', 'circle_id', 'joined_at'))
            }

        students_base = (_stats_population_base(student_sources, start, end, student_meta=student_meta)
                         if who in ('students', 'both') else None)
        staff_base = _stats_population_base(staff_sources, start, end) if who in ('staff', 'both') else None
        return {
            'students': students_base,
            'staff': staff_base,
            'sabr': _sabr_stats(start, end, circle, age_q,
                               circles if visible_ids is None
                               else [c for c in circles if c.id in visible_ids])
                    if who in ('students', 'both') else None,
            'has_birth_dates': (Student.objects.in_circles() if visible_ids is None else
                                Student.objects.in_circles().filter(circle_id__in=visible_ids))
                    .filter(birth_date__isnull=False).exists(),
        }

    bundle = cache_utils.stats_cached(
        # v2: الإحصاءات تُحسب للمسنَدين لحلقات فقط وبحلقة الطالب الحالية — مفتاح جديد
        # v3: سجل الحضور بلا حلقة — الأرقام تُحسب بالحلقة الحالية للطالب
        f'bundle:v5:{start}:{end}:{scope}:{who}:{age_min}:{age_max}:{today}:{visible_ids}',
        _build_bundle)

    try:
        page = int(g.get('page') or 1)
    except ValueError:
        page = 1
    q = (g.get('q') or '').strip()
    students_stats = (_stats_population_view(bundle['students'], sort=sort, top_limit=top_limit,
                                             page_size=25 if paginate else None, page=page, q=q, sort_dir=sort_dir)
                      if bundle['students'] is not None else None)
    staff_sort = sort if sort in ('absence', 'rate', 'name') else 'absence'
    staff_stats = (_stats_population_view(bundle['staff'], sort=staff_sort)
                   if bundle['staff'] is not None else None)

    filter_qs = request.GET.copy()
    for k in ('from', 'to', 'month', 'page'):
        filter_qs.pop(k, None)
    page_qs = request.GET.copy()
    page_qs.pop('page', None)

    # روابط فرز أعمدة الأشهر في جدول الطلاب (m_YYYY-MM)
    sort_links = _sort_links(request, sort, students_stats['sort_dir'] if students_stats else None,
                             [c['key'] for c in students_stats['month_cols']] if students_stats else ())
    if students_stats:
        students_stats['month_cols'] = [{**c, **sort_links['m_' + c['key']]} for c in students_stats['month_cols']]

    return {
        'active_nav': 'stats',
        'start': start, 'end': end, 'today': today,
        'days_span': (end - start).days + 1,
        'quick_ranges': quick_ranges, 'keep_qs': filter_qs.urlencode(),
        'circles': circles, 'scope': scope, 'circle': circle, 'who': who,
        'limited_to_circles': visible_ids is not None,
        'sort': sort, 'age_min': age_min, 'age_max': age_max,
        'sort_custom': sort not in _STATS_BASE_SORTS,       # فرز بعمود الجدول → خيار «حسب العمود المختار»
        'has_birth_dates': bundle['has_birth_dates'],
        'students_stats': students_stats, 'staff_stats': staff_stats,
        'sabr_stats': bundle['sabr'],
        'sort_links': sort_links,
        'q': q, 'page_qs': page_qs.urlencode(),
        'keep_qs_noq': '&'.join(f'{k}={v}' for k, v in page_qs.items() if k != 'q'),
        'first_record': first_record,
    }


def _sort_links(request, sort, direction, month_keys=()):
    """روابط ترويسات جدول الطلاب: الضغط يفرز، والضغط ثانيةً يعكس الاتجاه. month_keys = أعمدة الأشهر (YYYY-MM)."""
    base = request.GET.copy()
    for k in ('sort', 'dir', 'page'):
        base.pop(k, None)
    base = base.urlencode()
    out = {}
    for key in ('name', 'age', 'sabr', 'rate', 'diff', 'present', 'late', 'absence', 'excused', 'unrecorded', 'circle',
                *('m_' + mk for mk in month_keys)):
        active = key == sort
        nxt = ('asc' if direction == 'desc' else 'desc') if active else ''
        out[key] = {
            'url': f"?{base}{'&' if base else ''}sort={key}{'&dir=' + nxt if nxt else ''}#students-table",
            'arrow': (' ▼' if direction == 'desc' else ' ▲') if active else '',
        }
    return out


def _sabr_stats(start, end, circle, age_q, circles):
    """إحصائيات السبر ضمن الفترة والنطاق: العدد، نسبة الطلاب الذين سُبِروا، حسب الحلقة، وحسب الشهر."""
    from collections import Counter, defaultdict
    sq = {k.replace('student__', ''): v for k, v in age_q.items()}
    # السبر يخصّ الطلاب المسنَدين لحلقة فقط — لا مفصول ولا منتظر ولا موقوف
    students = Student.objects.in_circles().filter(**sq, circle_id__in=[c.id for c in circles])
    if circle:
        students = students.filter(circle=circle)
    stu = dict(students.values_list('id', 'circle_id'))
    rows = [(sid, d) for sid, d in Sabr.objects.filter(date__gte=start, date__lte=end, student_id__in=stu.keys())
            .values_list('student_id', 'date')]
    per_student = Counter(sid for sid, _ in rows)
    by_circle_students = Counter(stu.values())
    by_circle_sabr = Counter(stu[sid] for sid, _ in rows)
    by_circle_done = Counter(stu[sid] for sid in per_student)
    circle_rows = []
    for c in circles:
        if circle and c.id != circle.id:
            continue
        n = by_circle_students.get(c.id, 0)
        if not n:
            continue
        done = by_circle_done.get(c.id, 0)
        circle_rows.append({'label': c.name, 'students': n, 'done': done,
                            'pct': round(done / n * 100), 'count': by_circle_sabr.get(c.id, 0)})
    months = defaultdict(int)
    for _, d in rows:
        months[d.replace(day=1)] += 1
    total_students = len(stu)
    return {
        'count': len(rows),
        'students': total_students,
        'done': len(per_student),
        'pct': round(len(per_student) / total_students * 100) if total_students else 0,
        'avg': round(len(rows) / total_students, 1) if total_students else 0,
        'circles': circle_rows,
        'monthly': [{'label': f'{_MONTHS_AR[k.month - 1]} {k.year}', 'count': v} for k, v in sorted(months.items())],
    }


@login_required
def stats_page(request):
    return render(request, 'halaqat/stats.html', _stats_context(request, paginate=True))


@login_required
def export_stats_pdf(request):
    """تقرير PDF بكامل الإحصائيات حسب نفس الفلاتر (الشهر / النطاق / الفئة)."""
    from .pdf_reports import build_stats_pdf
    ctx = _stats_context(request)
    pdf_bytes = build_stats_pdf(ctx)
    scope_tag = f"circle{ctx['circle'].id}" if ctx['circle'] else 'all'
    filename = f"masjid_taha_stats_{ctx['start']}_{ctx['end']}_{scope_tag}_{ctx['who']}.pdf"
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# ============================================================
#  السبر: تسجيل آخر سبر لكل طالب
# ============================================================

def _sabr_item(sabr, today):
    return {
        'id': sabr.id,
        'date': sabr.date.isoformat(),
        'date_display': sabr.date.strftime('%Y-%m-%d'),
        'days_ago': (today - sabr.date).days,
        'notes': sabr.notes,
    }


def _sabr_payload(student):
    today = timezone.localdate()
    items = [_sabr_item(x, today) for x in student.sabrs.all()[:10]]
    return {
        'ok': True,
        'today': today.isoformat(),
        'student': {'id': student.id, 'name': student.name, 'circle': student.circle.name if student.circle else 'بلا حلقة'},
        'last': items[0] if items else None,
        'history': items,
        'total': student.sabrs.count(),
    }


def _parse_sabr_date(request):
    """يقرأ حقل date من POST (الافتراضي اليوم). يعيد (date, خطأ)."""
    raw = (request.POST.get('date') or '').strip()
    if not raw:
        return timezone.localdate(), None
    try:
        d = datetime.date.fromisoformat(raw)
    except ValueError:
        return None, 'تاريخ غير صالح'
    if d > timezone.localdate():
        return None, 'لا يمكن تسجيل سبر بتاريخ مستقبلي'
    return d, None


@login_required
def sabr_page(request):
    return render(request, 'halaqat/sabr.html', {
        'active_nav': 'sabr', 'today': timezone.localdate(),
        # الأستاذ يطّلع فقط ما لم تُمنح له صلاحية السبر؛ المشاهد يضيف ويعدّل
        'read_only': not has_cap(request.user, 'sabr.add'),
        'can_delete': has_cap(request.user, 'sabr.delete'),
    })


@login_required
def sabr_student_info(request, student_id):
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    if not can_use_student(request.user, student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    return JsonResponse(_sabr_payload(student))


@login_required
@require_POST
def sabr_add(request, student_id):
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    if not can_use_student(request.user, student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    d, err = _parse_sabr_date(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)
    notes = (request.POST.get('notes') or '').strip()
    Sabr.objects.create(student=student, date=d, notes=notes)
    return JsonResponse(_sabr_payload(student))


@login_required
@require_POST
def sabr_update(request, sabr_id):
    sabr = get_object_or_404(Sabr.objects.select_related('student', 'student__circle'), pk=sabr_id)
    if not can_use_student(request.user, sabr.student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    d, err = _parse_sabr_date(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)
    old = sabr.date
    sabr.date = d
    fields = ['date']
    if 'notes' in request.POST:
        sabr.notes = (request.POST.get('notes') or '').strip()
        fields.append('notes')
    sabr.save(update_fields=fields)
    _log_admin_action(request, f'✏️ تعديل سبر {sabr.student.name}: {old} ← {d}')
    return JsonResponse(_sabr_payload(sabr.student))


@login_required
@require_POST
def sabr_delete(request, sabr_id):
    sabr = get_object_or_404(Sabr.objects.select_related('student', 'student__circle'), pk=sabr_id)
    if not can_use_student(request.user, sabr.student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    student = sabr.student
    _log_admin_action(request, f'🗑 حذف سبر {student.name} بتاريخ {sabr.date}')
    sabr.delete()
    return JsonResponse(_sabr_payload(student))


# ============================================================
#  فرز الطلاب بالسحب والإفلات (لوحة التحكم): كل الحلقات حاويات، والطالب بطاقة تُنقل بينها
# ============================================================

def _log_student_move(request, text):
    """
    عمليات النقل تدخل نفس السجل المجمَّع (رسالة واحدة مختصرة لكل العمليات معاً،
    بعد دقيقتين) بدل رسالة مستقلة لكل حركة.
    """
    if not getattr(settings, 'TELEGRAM_LOG_ADMIN_ACTIONS', False):
        return
    who = request.user.get_username() if request.user.is_authenticated else 'غير معروف'
    queue_telegram_line('🔀 ' + text, who=who)


@admin_account_required
def teacher_links_page(request):
    """
    ربط كل أستاذ بحلقته — واجهة أفقية مبسّطة شبيهة بلوحة الفرز:
    بطاقة لكل حلقة مع أستاذها، ويمكن ربط حلقة بأستاذ آخر بشكل مؤقت ليوم واحد فقط
    (يرجع الأستاذ الأساسي تلقائياً بعد انتهاء اليوم).
    """
    circles = Circle.objects.select_related('teacher', 'substitute_teacher').order_by('display_order', 'name', 'id')
    teachers = list(Teacher.objects.order_by('name'))
    rows = [{
        'circle': c,
        'teacher': c.teacher,
        'substitute': c.substitute_teacher,
        'substitute_date': c.substitute_date,
        'students': c.current_student_count(),
    } for c in circles]
    return render(request, 'halaqat/teacher_links.html', {
        'active_nav': 'admin',
        'rows': rows,
        'teachers': teachers,
        'today': timezone.localdate(),
        'link_url': reverse('teacher_link_set'),
        'active_subs': sum(1 for r in rows if r['substitute_date'] == timezone.localdate()),
    })


@admin_account_required
@require_POST
def teacher_link_set(request):
    """
    يضبط أستاذ الحلقة:
      • mode=permanent: الأستاذ الأساسي (ويُلغى أي ربط مؤقت).
      • mode=temporary: أستاذ بديل ليوم محدد فقط (افتراضياً اليوم).
      • mode=clear: إزالة الأستاذ الأساسي.
    """
    cid = _pk_or_none(request.POST.get('circle_id'))
    if cid is None:
        return JsonResponse({'ok': False, 'error': 'معرّف الحلقة غير صالح'}, status=400)
    circle = get_object_or_404(Circle, pk=cid)
    mode = request.POST.get('mode') or 'permanent'
    raw_tid = (request.POST.get('teacher_id') or '').strip()
    tid = _pk_or_none(raw_tid)
    if raw_tid and tid is None:
        return JsonResponse({'ok': False, 'error': 'معرّف الأستاذ غير صالح'}, status=400)
    new_teacher = (request.POST.get('new_teacher_name') or '').strip()
    teacher = Teacher.objects.filter(pk=tid).first() if tid is not None else None
    if new_teacher:
        teacher = Teacher.get_or_create_by_name(new_teacher)      # الاسم غير فريد: لا نستعمل get_or_create
        _log_admin_action(request, f'➕ إضافة أستاذ: {teacher.name}')

    if mode == 'temporary':
        day = _parse_iso(request.POST.get('date') or '') or timezone.localdate()
        circle.substitute_teacher = teacher
        circle.substitute_date = day if teacher else None
        circle.save(update_fields=['substitute_teacher', 'substitute_date'])
        msg = (f'🔗 ربط مؤقت: {teacher.name} ← «{circle.name}» يوم {day}' if teacher
               else f'↩ إلغاء الربط المؤقت لـ «{circle.name}»')
    elif mode == 'clear':
        circle.teacher = None
        circle.substitute_teacher = None
        circle.substitute_date = None
        circle.save(update_fields=['teacher', 'substitute_teacher', 'substitute_date'])
        msg = f'➖ إزالة أستاذ «{circle.name}»'
    else:
        circle.teacher = teacher
        circle.substitute_teacher = None
        circle.substitute_date = None
        circle.save(update_fields=['teacher', 'substitute_teacher', 'substitute_date'])
        msg = f'🔗 ربط: {teacher.name if teacher else "بلا أستاذ"} ← «{circle.name}»'
    _log_admin_action(request, msg)

    return JsonResponse({'ok': True, 'circle': {
        'id': circle.id, 'name': circle.name,
        'teacher': circle.teacher.name if circle.teacher else '',
        'teacher_id': circle.teacher_id,
        'substitute': circle.substitute_teacher.name if circle.substitute_teacher else '',
        'substitute_id': circle.substitute_teacher_id,
        'substitute_date': circle.substitute_date.isoformat() if circle.substitute_date else '',
        'is_sub_now': circle.is_substituted_on(timezone.localdate()),
    }})


@admin_account_required
def sort_students_page(request):
    """
    لوحة الفرز: أربع حلقات في الشبكة + «الحاوية الفارغة» عموداً خامساً بطول الصفحة،
    وبطاقات الأساتذة (أساسي/بديل) بلون مختلف، وإضافة/حذف من نفس الصفحة.

    • الأستاذ الأساسي **لا يُضاف من هنا**: التعديل هنا «نقل» فقط — تُسحب بطاقة الأستاذ
      إلى حلقة أخرى، أو إلى الحاوية الفارغة فيصبح بلا حلقة. البديل يُضاف من صفحة
      «ربط الأساتذة» فقط.
    • كل بطاقة طالب تحمل نسبة حضوره في آخر شهر داخل دائرة مدرَّجة (أخضر ← أحمر)
      ووسم آخر سبر.
    • زر ✕ على كل بطاقة (طالب/أستاذ/حلقة) يضعها في **سلة الحذف** (تصبح شبه شفافة)،
      ويُثبَّت الحذف فعلياً عند تأكيد «حفظ الحذف» أو مغادرة الصفحة.
    """
    circles = list(Circle.objects.select_related('teacher', 'substitute_teacher')
                   .order_by('display_order', 'name', 'id'))
    from .quran import page_of
    # آخر صفحة مسمّعة لكل طالب (استعلام واحد)
    last = {}
    for sid, rid, date, to_page, ts, ta in (Student.objects.filter(recitations__isnull=False).order_by()
            .values_list('id', 'recitations__id', 'recitations__date',
                         'recitations__to_page', 'recitations__to_surah', 'recitations__to_ayah')):
        cur = last.get(sid)
        if cur is None or (date, rid) > (cur[0], cur[1]):
            last[sid] = (date, rid, to_page, ts, ta)

    # آخر سبر لكل طالب (تاريخ + مقتطف من الملاحظات) — استعلام واحد
    last_sabr = {}
    for sid, sdate, snores in (Sabr.objects.order_by().values_list('student_id', 'date', 'notes')):
        cur = last_sabr.get(sid)
        if cur is None or sdate > cur[0]:
            last_sabr[sid] = (sdate, (snores or '').strip())

    # نسبة الحضور في آخر شهر لكل طالب (استعلام واحد) — للتدريج اللوني
    from datetime import timedelta
    month_start = timezone.localdate() - timedelta(days=29)
    # من يملك سجلات **قبل** بداية الشهر → ليس جديداً. الباقي جديد.
    old_records = set(Attendance.objects.filter(date__lt=month_start)
                      .values_list('student_id', flat=True))
    tally = {}
    for sid, st, n in (Attendance.objects.filter(date__gte=month_start).order_by()
                       .values('student_id', 'status').annotate(n=Count('id'))
                       .values_list('student_id', 'status', 'n')):
        tally.setdefault(sid, {})[st] = n

    def grade_of(sid, joined=None):
        """
        تدريج اللون حسب حضور آخر شهر (100% أخضر تام ← 0% أحمر تام).

        **القاعدة:** أي طالب **لا يملك سجلات قبل شهر من الآن** فهو «جديد»
        (لا يُنظر إلى تاريخ انضمامه). من لديه سجلات قديمة تُعرض نسبته دائماً،
        و0% إن لم يحضر خلال الشهر.
        """
        t = tally.get(sid, {})
        attended = t.get('present', 0) + t.get('late', 0)
        counted = sum(t.values()) - t.get('excused', 0)
        is_new = sid not in old_records
        if is_new:
            return {'grade': 'new', 'rate': None, 'is_new': True, 'label': 'جديد',
                    'color': '#7A5AA8', 'ring': '#7A5AA8', 'ink': '#4d3471'}
        if t.get('excused') and not counted:
            return {'grade': 'excused', 'rate': None, 'is_new': False, 'label': 'بإذن',
                    'color': '#7D7468', 'ring': '#7D7468', 'ink': '#554e45'}
        rate = round(attended * 100 / counted) if counted else 0
        if rate >= 90:
            return {'grade': 'g90', 'rate': rate, 'is_new': is_new, 'label': 'ممتاز',
                    'color': '#2E7D46', 'ring': '#2E7D46', 'ink': '#1f5530'}
        if rate >= 75:
            return {'grade': 'g75', 'rate': rate, 'is_new': is_new, 'label': 'جيد جداً',
                    'color': '#4E9B45', 'ring': '#4E9B45', 'ink': '#376e31'}
        if rate >= 60:
            return {'grade': 'g60', 'rate': rate, 'is_new': is_new, 'label': 'جيد',
                    'color': '#8DB33C', 'ring': '#8DB33C', 'ink': '#5f7a26'}
        if rate >= 40:
            return {'grade': 'g40', 'rate': rate, 'is_new': is_new, 'label': 'متوسّط',
                    'color': '#D9A521', 'ring': '#D9A521', 'ink': '#8a6410'}
        if rate >= 25:
            return {'grade': 'g25', 'rate': rate, 'is_new': is_new, 'label': 'ضعيف',
                    'color': '#DE7A2A', 'ring': '#DE7A2A', 'ink': '#98521a'}
        if rate >= 10:
            return {'grade': 'g10', 'rate': rate, 'is_new': is_new, 'label': 'متعثّر',
                    'color': '#CF4A32', 'ring': '#CF4A32', 'ink': '#8d3020'}
        return {'grade': 'g0', 'rate': rate, 'is_new': is_new, 'label': 'خطر',
                'color': '#B02A22', 'ring': '#B02A22', 'ink': '#7a1c16'}

    def sabr_of(sid):
        """وسم آخر سبر: التاريخ + مقتطف قصير من التفاصيل."""
        rec = last_sabr.get(sid)
        if not rec:
            return None
        sdate, notes = rec
        snippet = re.sub(r'\s+', ' ', notes)[:46]
        return {'date': sdate.isoformat(),
                'days': (timezone.localdate() - sdate).days,
                'notes': snippet,
                'count': sabr_counts.get(sid, 0)}

    sabr_counts = dict(Sabr.objects.order_by().values('student_id')
                       .annotate(n=Count('id')).values_list('student_id', 'n'))

    by_circle, parked, waiting = {c.id: [] for c in circles}, [], []
    total = 0
    for sid, name, cid, birth, parked_at, joined, waiting_since in (
            Student.objects.active().order_by('name')
            .values_list('id', 'name', 'circle_id', 'birth_date', 'parked_at', 'joined_at', 'waiting_since')):
        rec = last.get(sid)
        # بلا حلقة وغير موقوف = قائمة الانتظار: مسجَّل بكل بياناته ولا سجلات حضور/غياب له.
        is_waiting = cid is None and parked_at is None
        card = {'id': sid, 'name': name,
                'last_page': (rec[2] or page_of(rec[3], rec[4])) if rec else None,
                'birth_year': birth.year if birth else None,
                'parked': parked_at is not None,
                'waiting': is_waiting,
                'waiting_since': waiting_since,
                'sabr': sabr_of(sid),
                'grade': grade_of(sid)}
        total += 1
        if is_waiting:
            waiting.append(card)
        elif parked_at is not None:
            parked.append(card)
        else:
            by_circle.setdefault(cid, []).append(card)

    # بطاقات الأساتذة: من له حلقات/دورات يظهر في حلقه، ومن لا حلقة له يظهر في الحاوية الفارغة
    teacher_cards = list(Teacher.objects.annotate(
        n_circles=Count('circles', distinct=True), n_courses=Count('courses', distinct=True)
    ).order_by('name').values('id', 'name', 'n_circles', 'n_courses'))
    board_teachers = [t for t in teacher_cards if t['n_circles'] or t['n_courses']]
    free_teachers_cards = [t for t in teacher_cards if not t['n_circles'] and not t['n_courses']]

    today = timezone.localdate()
    boards = []
    for c in circles:
        boards.append({
            'circle': c,
            'students': by_circle.get(c.id, []),
            'sub_active': c.is_substituted_on(today),
        })

    return render(request, 'halaqat/sort_students.html', {
        'boards': boards,
        'parked': parked,
        'teachers': board_teachers,
        'free_teachers': free_teachers_cards,
        'waiting': waiting,
        'total_students': total,
        'total_parked': len(parked),
        'total_waiting': len(waiting),
        'today': today,
        'active_nav': 'admin',
    })


@admin_account_required
@require_POST
def sort_students_move(request):
    """
    ينقل طالباً: إلى حلقة أخرى (سجلات حضوره السابقة تبقى)، أو إلى الحاوية الفارغة (parked،
    يُخفى من الحضور/التسميع حتى يُعاد إلى حلقة). circle_id = "park" للوضع في الحاوية.
    """
    try:
        student_id = int(request.POST.get('student_id', ''))
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'بيانات غير صالحة'}, status=400)
    target_raw = (request.POST.get('circle_id') or '').strip()
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    old = student.circle
    parking = target_raw in ('park', '0', '')

    was_waiting = student.is_waiting

    # ↪ إلى قائمة الانتظار: يُرفع من حلقته ويصبح بلا حلقة — ولا سجلات حضور جديدة له.
    if target_raw == 'waiting':
        Student.objects.filter(pk=student.id).update(
            circle=None, parked_at=None,
            waiting_since=student.waiting_since or timezone.now(),
            updated_at=timezone.now())
        cache_utils.invalidate_reference()   # update() لا يُطلق post_save
        cache_utils.invalidate_stats()
        _log_student_move(request, f'{student.name}: إلى قائمة الانتظار (من «{old.name if old else "بلا حلقة"}»)')
        return JsonResponse({
            'ok': True,
            'student': {'id': student.id, 'name': student.name},
            'from': {'id': old.id if old else 'waiting', 'name': old.name if old else 'قائمة الانتظار',
                     'count': Student.objects.in_circles().filter(circle_id=old.id).count() if old else 0},
            'to': {'id': 'waiting', 'name': 'قائمة الانتظار',
                   'count': Student.objects.waiting().count()},
            'waiting_count': Student.objects.waiting().count(),
            'parked_count': Student.objects.filter(parked_at__isnull=False).count(),
        })

    old_name = old.name if old else ('قائمة الانتظار' if was_waiting else 'الحاوية الفارغة')
    if parking:
        if student.parked_at is None:
            student.parked_at = timezone.now()
            student.waiting_since = None
            student.save(update_fields=['parked_at', 'waiting_since', 'updated_at'])
            _log_student_move(request, f'{student.name}: أُخرج من «{old_name}» إلى الحاوية الفارغة')
        target_id, target_name = 'park', 'الحاوية الفارغة'
    else:
        try:
            target_id = int(target_raw)
        except ValueError:
            return JsonResponse({'ok': False, 'error': 'بيانات غير صالحة'}, status=400)
        target = get_object_or_404(Circle, pk=target_id)
        target_name = target.name
        changed = (old is None) or old.id != target.id or student.parked_at is not None
        if was_waiting:
            # من قائمة الانتظار إلى حلقة: تبدأ سجلات الحضور من اليوم، ولا سجل قبلها.
            student.join_circle(target)
        else:
            student.circle = target
            student.parked_at = None
            if changed:
                student.save(update_fields=['circle', 'parked_at', 'updated_at'])
        if changed:
            cache_utils.invalidate_stats()
            _log_student_move(request, (f'{student.name}: من قائمة الانتظار إلى «{target.name}»'
                                        if was_waiting
                                        else f'{student.name}: «{old_name}» ← «{target.name}»'))
        if was_waiting:
            waiting_left = Student.objects.waiting().count()
            counts = dict(Student.objects.active().filter(circle_id=target_id, parked_at__isnull=True)
                          .values('circle_id').annotate(n=Count('id')).values_list('circle_id', 'n'))
            return JsonResponse({
                'ok': True, 'waiting_left': waiting_left,
                'student': {'id': student.id, 'name': student.name},
                'from': {'id': 'waiting', 'name': 'قائمة الانتظار', 'count': waiting_left},
                'to': {'id': target_id, 'name': target_name, 'count': counts.get(target_id, 0)},
                'parked_count': Student.objects.filter(parked_at__isnull=False).count(),
            })

    count_ids = {c for c in ([old.id if old else None] + ([] if parking else [target_id])) if c}
    counts = dict(Student.objects.active().filter(circle_id__in=count_ids, parked_at__isnull=True)
                  .values('circle_id').annotate(n=Count('id')).values_list('circle_id', 'n'))
    parked_count = Student.objects.filter(parked_at__isnull=False).count()
    return JsonResponse({
        'ok': True,
        'student': {'id': student.id, 'name': student.name},
        'from': {'id': old.id if old else ('waiting' if was_waiting else 'park'), 'name': old_name,
                 'count': counts.get(old.id, 0) if old else (
                     Student.objects.waiting().count() if was_waiting else parked_count)},
        'to': {'id': target_id, 'name': target_name,
               'count': parked_count if parking else counts.get(target_id, 0)},
        'parked_count': parked_count,
    })


@admin_account_required
@require_POST
def sort_students_add(request):
    """
    إضافة سريعة من داخل لوحة الفرز (بلا مغادرة الصفحة):
      kind=student: name + circle (أو park للحاوية الفارغة) [+ birth_date]
      kind=teacher: name [+ phone]
      kind=circle : name [+ teacher_id]
    تعيد بيانات البطاقة الجديدة لتُدرج في مكانها.
    """
    kind = request.POST.get('kind')
    name = (request.POST.get('name') or '').strip()
    if not name:
        return JsonResponse({'ok': False, 'error': 'الاسم مطلوب'}, status=400)

    if kind == 'teacher':
        teacher = Teacher.objects.create(name=name[:150], phone=(request.POST.get('phone') or '')[:20])
        _log_admin_action(request, f'➕ إضافة أستاذ: {teacher.name}')
        return JsonResponse({'ok': True, 'teacher': {'id': teacher.id, 'name': teacher.name}})

    if kind == 'circle':
        teacher = None
        tid = _pk_or_none(request.POST.get('teacher_id'))
        if tid is not None:
            teacher = Teacher.objects.filter(pk=tid).first()
        circle = Circle.objects.create(name=name[:150], teacher=teacher)
        _log_admin_action(request, f'➕ إضافة حلقة: {circle.name}' + (f' ({teacher.name})' if teacher else ''))
        return JsonResponse({'ok': True, 'circle': {
            'id': circle.id, 'name': circle.name,
            'teacher': teacher.name if teacher else '',
            'teacher_id': teacher.id if teacher else None,
        }})

    if kind == 'student':
        circle_raw = (request.POST.get('circle_id') or '').strip()
        parking = circle_raw in ('park', '0', '')
        waiting = circle_raw == 'waiting'
        circle = None if parking or waiting else Circle.objects.filter(pk=_pk_or_none(circle_raw)).first()
        if not (parking or waiting) and circle is None:
            return JsonResponse({'ok': False, 'error': 'اختر الحلقة'}, status=400)
        # سنة الميلاد فقط: رقم السنة يُحوَّل إلى 1 يناير، ولا يُقبل تاريخ كامل من عميل قديم
        try:
            birth = _birth_from_input(request.POST.get('birth_date'))
        except ValueError as exc:
            return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
        # الحاوية الفارغة تحتاج حلقة مرجعية (الحقل إلزامي) — نستخدم أول حلقة مع وضع الطالب «مؤقتاً»
        # «قائمة الانتظار»: يُسجَّل بلا حلقة إطلاقاً (لا حاجة لأي حلقة موجودة).
        if waiting:
            student = Student.objects.create(
                name=name[:150], circle=None, birth_date=birth,
                waiting_since=timezone.now(),
            )
            _log_admin_action(request, '⏳ تسجيل في قائمة الانتظار: ' + student.name)
            return JsonResponse({'ok': True, 'student': {
                'id': student.id, 'name': student.name, 'last_page': None,
                'birth_year': birth.year if birth else None, 'parked': False,
                'waiting': True, 'circle_id': 'waiting',
            }})
        holder = circle or Circle.objects.order_by('display_order', 'id').first()
        if holder is None:
            return JsonResponse({'ok': False, 'error': 'أضف حلقة أولاً (لا توجد أي حلقة)'}, status=400)
        student = Student.objects.create(
            name=name[:150], circle=holder,
            birth_date=birth, parked_at=timezone.now() if parking else None,
        )
        _log_admin_action(request, '➕ إضافة طالب: ' + student.name +
                          (' — الحاوية الفارغة' if parking else f' — {student.circle.name}'))
        return JsonResponse({'ok': True, 'student': {
            'id': student.id, 'name': student.name, 'last_page': None,
            'birth_year': birth.year if birth else None, 'parked': parking,
            'circle_id': 'park' if parking else student.circle_id,
        }})

    if kind == 'link':       # ربط أستاذ بحلقة (أساسي أو بديل ليوم واحد)
        cid = _pk_or_none(request.POST.get('circle_id'))
        tid = _pk_or_none(request.POST.get('teacher_id'))
        circle = get_object_or_404(Circle, pk=cid)
        teacher = Teacher.objects.filter(pk=tid).first() if tid is not None else None
        if request.POST.get('temporary') in ('1', 'true', 'on'):
            circle.substitute_teacher = teacher
            circle.substitute_date = _parse_iso(request.POST.get('date') or '') or timezone.localdate()
            circle.save(update_fields=['substitute_teacher', 'substitute_date'])
            _log_admin_action(request, f'🔗 ربط مؤقت: {teacher.name if teacher else "بلا أستاذ"} ← «{circle.name}» '
                                       f'يوم {circle.substitute_date}')
        else:
            circle.teacher = teacher
            circle.substitute_teacher = None
            circle.substitute_date = None
            circle.save(update_fields=['teacher', 'substitute_teacher', 'substitute_date'])
            _log_admin_action(request, f'🔗 ربط أستاذ: {teacher.name if teacher else "بلا أستاذ"} ← «{circle.name}»')
        return JsonResponse({'ok': True, 'circle': {
            'id': circle.id, 'name': circle.name,
            'teacher': circle.teacher.name if circle.teacher else '',
            'teacher_id': circle.teacher_id,
            'substitute': (circle.substitute_teacher.name if circle.substitute_teacher else None),
            'substitute_id': circle.substitute_teacher_id,
            'substitute_date': circle.substitute_date.isoformat() if circle.substitute_date else None,
        }})

    return JsonResponse({'ok': False, 'error': 'نوع غير معروف'}, status=400)


@admin_account_required
@require_POST
def sort_students_teacher_move(request):
    """
    «تعديل» أستاذ من لوحة الفرز = **نقل** لا إضافة:
      • circle_id = حلقة  → يصبح أستاذها الأساسي (ويُلغى الربط المؤقت).
      • circle_id = park  → يبقى بلا حلقة (يُفصل عن حلقته الحالية).
    إضافة الأستاذ البديل ليست في هذه الصفحة — مكانها صفحة «ربط الأساتذة».
    """
    tid = _pk_or_none(request.POST.get('teacher_id'))
    if tid is None:
        return JsonResponse({'ok': False, 'error': 'معرّف الأستاذ غير صالح'}, status=400)
    teacher = get_object_or_404(Teacher, pk=tid)
    target_raw = (request.POST.get('circle_id') or '').strip()
    current = list(Circle.objects.filter(teacher=teacher))

    if target_raw in ('park', '0', ''):
        if current:
            Circle.objects.filter(teacher=teacher).update(teacher=None)
            _log_student_move(request, f'{teacher.name}: أُخرج من «{current[0].name}» إلى الحاوية الفارغة')
        return JsonResponse({'ok': True, 'teacher': {
            'id': teacher.id, 'name': teacher.name, 'where': 'park',
            'from': current[0].id if current else None,
            'cleared': [c.id for c in current],
        }})

    target_id = _pk_or_none(target_raw)
    if target_id is None:
        return JsonResponse({'ok': False, 'error': 'معرّف الحلقة غير صالح'}, status=400)
    target = get_object_or_404(Circle, pk=target_id)
    old_teacher = target.teacher
    # نقل: يُزال من بقية الحلقات ويصبح أستاذ هذه الحلقة (أساسياً)
    cleared = [c.id for c in current if c.id != target.id]
    if cleared:
        Circle.objects.filter(id__in=cleared).update(teacher=None)
    Circle.objects.filter(pk=target.id).update(
        teacher=teacher, substitute_teacher=None, substitute_date=None)
    _log_student_move(request, f'{teacher.name}: أصبح أستاذ «{target.name}»')
    return JsonResponse({'ok': True, 'teacher': {
        'id': teacher.id, 'name': teacher.name, 'where': target.id,
        'from': current[0].id if current else None,
        'cleared': cleared,
        'replaced': old_teacher.name if old_teacher and old_teacher.id != teacher.id else None,
        'replaced_id': old_teacher.id if old_teacher and old_teacher.id != teacher.id else None,
    }})


@admin_account_required
@require_POST
def sort_students_delete(request):
    """
    تنفيذ حذف **نهائي** لِما وُضع في سلة الحذف (عند تأكيد المستخدم أو مغادرة الصفحة):
      kind=student + ids=1,2,3
      kind=teacher + ids=…
      kind=circle  + ids=…  (يُحذف طلابها معها — CASCADE — ويُعاد عددهم للتأكيد)
    """
    kind = request.POST.get('kind')
    raw = request.POST.get('ids') or ''
    ids = [int(x) for x in re.findall(r'\d+', raw)]
    if not ids:
        return JsonResponse({'ok': False, 'error': 'لا عناصر للحذف'}, status=400)

    if kind == 'student':
        # فصل لا حذف: سجل الطالب وحضوره وتسميعه تبقى، ويختفي من الحلقات والحضور،
        # ويمكن إعادته من صفحة «المفصولون».
        qs = Student.objects.filter(id__in=ids, withdrawn_at__isnull=True)
        names = list(qs.values_list('name', flat=True))[:5]
        now = timezone.now()
        n = qs.update(withdrawn_at=now, withdrawn_reason='', parked_at=None, updated_at=now)
        _log_admin_action(request, f'🚪 فصل {n} طالب من لوحة الفرز: {", ".join(names)}')
        return JsonResponse({'ok': True, 'deleted': 'student', 'count': n, 'withdrawn': n})

    if kind == 'teacher':
        qs = Teacher.objects.filter(id__in=ids)
        names = list(qs.values_list('name', flat=True))[:5]
        Circle.objects.filter(teacher_id__in=ids).update(teacher=None)
        Circle.objects.filter(substitute_teacher_id__in=ids).update(
            substitute_teacher=None, substitute_date=None)
        n = qs.delete()[0]
        _log_admin_action(request, f'🗑 حذف أستاذ من لوحة الفرز: {", ".join(names)}')
        return JsonResponse({'ok': True, 'deleted': 'teacher', 'count': n})

    if kind == 'circle':
        qs = Circle.objects.filter(id__in=ids)
        names = list(qs.values_list('name', flat=True))[:5]
        # طلاب الحلقة يبقون: يصبحون بلا حلقة (circle=None) وسجلاتهم محفوظة.
        Student.objects.filter(circle_id__in=ids).update(
            circle=None, parked_at=timezone.now(), updated_at=timezone.now())
        n = qs.delete()[0]
        _log_admin_action(request, f'🗑 حذف حلقة من لوحة الفرز: {", ".join(names)}')
        return JsonResponse({'ok': True, 'deleted': 'circle', 'count': n})

    return JsonResponse({'ok': False, 'error': 'نوع غير معروف'}, status=400)


@admin_account_required
@require_POST
def sort_students_circle_delete_info(request):
    """تفاصيل تأكيد حذف حلقة: عدد طلابها (سيُحذفون معها)."""
    cid = _pk_or_none(request.POST.get('circle_id'))
    if cid is None:
        return JsonResponse({'ok': False, 'error': 'معرّف غير صالح'}, status=400)
    circle = get_object_or_404(Circle, pk=cid)
    return JsonResponse({'ok': True, 'circle': {
        'id': circle.id, 'name': circle.name,
        'students': circle.current_student_count(),
        'teacher': circle.teacher.name if circle.teacher else '',
    }})


# ============================================================
#  التسميع: تسجيل ما سمّعه الطلاب من القرآن الكريم، حلقةً حلقة
# ============================================================

def _twin_of(rec):
    """
    الشقّ الآخر من سرد بين طالبين — أو None.
    يعتمد على pair_sibling، ويقع احتياطاً على (نفس التاريخ + نفس النطاق + الزميل المتبادل)
    كي يُحذف الشقّان حتى لو انقطع الرابط في سجل قديم.
    """
    if not rec.partner_id:
        return None
    if rec.pair_sibling_id:
        twin = Recitation.objects.filter(pk=rec.pair_sibling_id).first()
        if twin and twin.partner_id == rec.student_id:
            return twin
    return (Recitation.objects
            .filter(student_id=rec.partner_id, partner_id=rec.student_id,
                    date=rec.date, from_page=rec.from_page, to_page=rec.to_page)
            .exclude(pk=rec.pk).first())


def _recitation_item(r, today):
    return {
        'id': r.id,
        'date': r.date.isoformat(),
        'date_display': r.date.strftime('%Y-%m-%d'),
        'days_ago': (today - r.date).days,
        'kind': r.kind, 'kind_display': r.get_kind_display(),
        'mode': r.mode or 'pages',
        'from_page': r.from_page, 'to_page': r.to_page, 'pages': _tidy_pages(r.page_amount),
        'fraction': r.fraction, 'amount_display': r.amount_display,
        'surah': r.surah, 'surah_name': r.surah_name,
        'from_surah': r.from_surah, 'from_ayah': r.from_ayah,
        'to_surah': r.to_surah, 'to_ayah': r.to_ayah,
        'range': r.range_display, 'ayahs': r.ayah_count,
        'grade': r.grade, 'grade_display': r.get_grade_display() if r.grade else '',
        'partner_id': r.partner_id, 'partner_name': r.partner_name,
        'partner_role': r.partner_role,
        'partner_role_display': r.get_partner_role_display() if r.partner_role else '',
        'notes': r.notes_display,
        'naqarat': r.naqarat, 'raddat': r.raddat,
    }


def _recitation_payload(student, on_date=None):
    """بيانات الطالب وآخر تسميعاته (+ تسميع اليوم المعروض في الصفحة إن حُدِّد on_date)."""
    today = timezone.localdate()
    qs = student.recitations.all()                      # الأحدث أولاً (ترتيب النموذج)
    items = [_recitation_item(x, today) for x in qs[:15]]
    payload = {
        'ok': True,
        'today': today.isoformat(),
        'student': {'id': student.id, 'name': student.name,
                    'circle': student.circle.name if student.circle else 'بلا حلقة', 'circle_id': student.circle_id},
        'history': items,
        'last': next((i for i in items if i['partner_role'] != 'listener'), None),   # المُسرَد له ليس تسميعاً له
        'last_new_page': _last_recited_page(student),   # لأول صفحة غير مسمّعة
        'new_partial': _new_partial_page(student),       # صفحة حفظ ناقصة (بالأرباع) يجب إكمالها أولاً
        'total': qs.count(),
    }
    if on_date:
        payload['day'] = [_recitation_item(x, today) for x in qs.filter(date=on_date).order_by('id')]
    return payload


def _last_recited_page(student):
    """
    آخر صفحة وصلها الطالب في **حفظه** (يتجاهل المراجعة والقراءة على الحاضر)،
    فمنها يُحسب أول صفحة غير مسمّعة للحفظ الجديد. None إن لم يحفظ شيئاً بعد.
    """
    from django.db.models import Max
    last = (student.recitations.filter(kind='new').exclude(partner_role='listener').exclude(mode='surah')
            .aggregate(m=Max('to_page')).get('m'))
    return last or None


def _tidy_pages(value):
    """عدد صفحات صحيح إن كان صحيحاً، وإلا كسر (0.5 …) — لعرض «2» لا «2.0»."""
    return int(value) if float(value).is_integer() else value


def _new_quarters_by_page(student):
    """{صفحة: أرباع محفوظة حفظاً جديداً (1–4)} من تسجيلات وضع الصفحات (المُسرَد له لا يُحتسب)."""
    done = {}
    rows = (student.recitations.filter(kind='new', mode='pages', from_page__isnull=False)
            .exclude(partner_role='listener').values_list('from_page', 'to_page', 'fraction'))
    for fp, tp, fr in rows:
        tp = tp or fp
        if fr in Recitation.FRACTION_LABELS and fp == tp:
            done[fp] = min(4, done.get(fp, 0) + fr)
        else:
            for p in range(fp, tp + 1):
                done[p] = 4
    return done


def _new_partial_page(student):
    """{'page': P, 'remaining': r, 'label': …} إن كانت آخر صفحة حفظ ناقصة، وإلا None."""
    done = _new_quarters_by_page(student)
    if not done:
        return None
    last = max(done)
    if done[last] >= 4:
        return None
    rem = 4 - done[last]
    return {'page': last, 'remaining': rem, 'label': Recitation.FRACTION_LABELS[rem]}


def _check_new_pages(student, from_page, to_page, fraction):
    """
    «الحفظ الجديد» بالصفحات لا يكرر ولا يتخطّى: يبدأ بعد آخر صفحة مكتملة.
    إن كانت آخر صفحة ناقصة (ربع/نصف…) فلا يُسجَّل إلا الباقي منها بما لا يزيد عن المتبقي.
    يعيد نص الخطأ أو None.
    """
    done = _new_quarters_by_page(student)
    if not done:
        return None
    last_end = max(done)
    nxt = min(last_end + 1, quran.LAST_PAGE)
    if done[last_end] < 4:
        rem = 4 - done[last_end]
        label = Recitation.FRACTION_LABELS[rem]
        if from_page != last_end or to_page != last_end or not fraction:
            return (f'أكمل الصفحة {last_end} أولاً: بقي منها {label} — '
                    f'سجّلها بالجزء المتبقي ثم انتقل للصفحة {nxt}')
        if fraction > rem:
            return f'الصفحة {last_end} بقي منها {label} فقط — لا يمكن تسجيل أكثر من ذلك'
        return None
    if from_page <= last_end:
        return (f'الحفظ الجديد يبدأ بعد الصفحة المسمّعة الأخيرة ({last_end}) — '
                f'ابدأ من الصفحة {nxt} فما بعدها')
    if from_page > last_end + 1:
        return f'لا تتخطَّ صفحة: التالية للحفظ بعد الصفحة {last_end} هي {nxt}'
    return None


def _parse_recitation_post(request, student=None, existing=None):
    """
    يقرأ حقول التسميع من POST ويتحقق منها. يعيد (قيم النموذج، نص الخطأ).
    طريقتان:
      • pages: from_page/to_page (صفحة واحدة إن لم تُحدَّد النهاية).
      • surah: surah + from_page/to_page من صفحات تلك السورة (آخر جزأين فقط).
    """
    post = request.POST
    raw = (post.get('date') or '').strip()
    if raw:
        d = _parse_iso(raw)
        if d is None:
            return None, 'تاريخ غير صالح'
        if d > timezone.localdate():
            return None, 'لا يمكن تسجيل تسميع بتاريخ مستقبلي'
    else:
        d = timezone.localdate()

    def _int(name):
        try:
            return int(post.get(name, ''))
        except (TypeError, ValueError):
            return None

    mode = post.get('mode') or 'pages'
    if mode not in ('pages', 'surah'):
        mode = 'pages'

    kind = post.get('kind') or (existing.kind if existing is not None else 'new')
    if kind not in dict(Recitation.KIND_CHOICES):
        return None, 'نوع التسميع غير صالح'
    if (existing is not None and existing.partner_role == 'listener'
            and existing.kind == 'review' and kind != 'review'):
        return None, 'هذا سجل استماع في سرد؛ غيّر النوع من سجل السارد'

    surah = None
    if mode == 'surah':
        surah = _int('surah')
        if not surah or surah not in quran.AYAH_COUNT:
            return None, 'اختر السورة'
        if not quran.is_surah_mode_surah(surah):
            return None, 'وضع «أسماء السور» لآخر جزأين فقط (الملك ← الناس)؛ استخدم الصفحات لهذه السورة'
        first_pg, last_pg = quran.surah_pages(surah)

    from_page, to_page = _int('from_page'), _int('to_page')
    if to_page is None:
        to_page = from_page
    if not from_page:
        return None, 'اختر صفحة التسميع'
    # الصفحة الأولى قبل الأخرى حتماً: «من» يجب أن تسبق «إلى»، لا نعكس صامتين.
    if to_page < from_page:
        return None, (f'«من صفحة» ({from_page}) يجب أن تكون قبل «إلى صفحة» ({to_page}) — '
                      f'رتّب النطاق تصاعدياً')
    if not (1 <= from_page <= quran.LAST_PAGE) or not (1 <= to_page <= quran.LAST_PAGE):
        return None, f'رقم الصفحة يجب أن يكون بين 1 و{quran.LAST_PAGE}'
    if mode == 'surah':
        if not (first_pg <= from_page <= last_pg and first_pg <= to_page <= last_pg):
            return None, f'صفحات سورة {quran.SURAH_NAME[surah]} هي {first_pg}–{last_pg}'

    fraction = _int('fraction') or None
    if fraction is not None:
        if mode != 'pages':
            return None, 'ربع/نصف الصفحة متاح في وضع الصفحات فقط'
        if fraction not in Recitation.FRACTION_LABELS:
            return None, 'جزء الصفحة غير صالح (ربع أو نصف أو ثلاثة أرباع)'
        if from_page != to_page:
            return None, 'ربع/نصف الصفحة يخص صفحة واحدة فقط'

    fs, fa = quran.page_start(from_page)
    ts, ta = quran.page_end(to_page)
    err = quran.validate_range(fs, fa, ts, ta)
    if err:
        return None, err

    # «الحفظ الجديد» لا يكرر ما سُمِّع: البداية بعد آخر صفحة وصلها الطالب حتماً،
    # والنطاق تصاعدي (الصفحة الأولى قبل الأخرى). المراجعة والقراءة بلا قيد.
    # وضع السور: يُحفظ الجزآن الأخيران غالباً من الناس صعوداً، وتجتمع سور في صفحة واحدة،
    # فيُمنع فقط تكرار السورة نفسها على الصفحات نفسها.
    if kind == 'new' and student is not None and mode == 'surah':
        if student.recitations.filter(kind='new', mode='surah', surah=surah,
                                      from_page__lte=to_page, to_page__gte=from_page).exclude(partner_role='listener').exists():
            return None, f'سورة {quran.SURAH_NAME[surah]} مسجّلة حفظاً من قبل — استخدم «مراجعة»'
    elif kind == 'new' and student is not None:
        err = _check_new_pages(student, from_page, to_page, fraction)
        if err:
            return None, err

    grade = post.get('grade') or ''
    if grade and grade not in dict(Recitation.GRADE_CHOICES):
        return None, 'التقدير غير صالح'
    # «يسرد مع الطالب»: طالب آخر من نفس الحلقة (اختياري). يُحفظ اسمه وقت التسميع.
    partner = None
    partner_name = ''
    raw_partner = (post.get('partner_id') or '').strip()
    if raw_partner and kind != 'review':
        # سجل سرد قديم من قبل هذا القيد: يبقى قابلاً للتعديل ما دام نوعه وزميله كما هما
        legacy = (existing is not None and existing.kind == kind
                  and str(existing.partner_id or '') == raw_partner)
        if not legacy:
            return None, 'السرد مع طالب آخر متاح عند اختيار «مراجعة» فقط'
    if raw_partner:
        pid = _pk_or_none(raw_partner)
        if pid:
            partner = Student.objects.filter(pk=pid).first()
            if partner is None:
                return None, 'الطالب المشارك في السرد غير موجود'
            user = getattr(request, 'user', None)
            if user is not None and not can_use_student(user, partner):
                return None, 'الطالب المشارك ليس في حلقاتك'
            if student is not None and partner.id == student.id:
                return None, 'لا يمكن أن يسرد الطالب مع نفسه — اختر طالباً آخر'
            partner_name = partner.name[:150]

    # النقرات والردات: ما لم يُرسَل لا يُلمس (عميل قديم لا يصفّر المخزّن)
    counters = {}
    for name, label in (('naqarat', 'النقرات'), ('raddat', 'الردّات')):
        raw_count = str(post.get(name, '') or '').strip()
        if not raw_count:
            continue
        value = _int(name)
        if value is None or not 0 <= value <= 999:
            return None, f'عدد {label} يجب أن يكون بين 0 و999'
        counters[name] = value

    return {
        **counters,
        'date': d, 'kind': kind, 'grade': grade, 'mode': mode,
        'from_page': from_page, 'to_page': to_page, 'fraction': fraction,
        'surah': surah if mode == 'surah' else None,
        'from_surah': fs, 'from_ayah': fa, 'to_surah': ts, 'to_ayah': ta,
        'partner': partner, 'partner_name': partner_name,
        'notes': (post.get('notes') or '').strip()[:255],
    }, None


@login_required
def recitation_page(request):
    """
    «الدورات القرآنية»: الحضور والتسميع في صفحة واحدة — لكل طالب مربع حضور
    (حاضر/تأخر/إذن/غائب) بجانبه زر «＋ تسميع» بالصفحات (وأسماء السور في آخر جزأين).
    """
    from collections import defaultdict
    from django.db.models import Max
    # بطاقات الحلقات: حساب الأستاذ يرى حلقاته فقط (المدير يرى الكل)
    circles = scoped_circles(request.user, cache_utils.circles())
    today = timezone.localdate()
    selected_date = _parse_iso(request.GET.get('date')) or today
    if selected_date > today:
        selected_date = today

    circle = prev_circle = next_circle = None
    circle_obj = None
    if circles:
        wanted = request.GET.get('circle')
        circle = next((c for c in circles if str(c['id']) == str(wanted)), None) or circles[0]
        idx = [c['id'] for c in circles].index(circle['id'])
        prev_circle = circles[idx - 1] if idx > 0 else None
        next_circle = circles[idx + 1] if idx < len(circles) - 1 else None
        circle_obj = Circle.objects.select_related('teacher', 'substitute_teacher').get(pk=circle['id'])

    students = list(Student.objects.active().filter(circle_id=circle['id'], parked_at__isnull=True)
                    .order_by('name')) if circle else []
    ids = [st.id for st in students]
    last_by, day_by = {}, defaultdict(list)
    attendance_by = {}
    if ids:
        # آخر تسميع لكل طالب: أحدث تاريخ ثم أكبر معرّف في ذلك اليوم (استعلامان صغيران بدل جلب كل السجلات)
        latest = dict(Recitation.objects.filter(student_id__in=ids).exclude(partner_role='listener').order_by()
                      .values('student_id').annotate(d=Max('date')).values_list('student_id', 'd'))
        for r in Recitation.objects.filter(student_id__in=ids, date__in=set(latest.values())).exclude(partner_role='listener').order_by('id'):
            if latest.get(r.student_id) == r.date:
                last_by[r.student_id] = r
        for r in Recitation.objects.filter(student_id__in=ids, date=selected_date).exclude(partner_role='listener').order_by('id'):
            day_by[r.student_id].append(r)
        attendance_by = dict(Attendance.objects.filter(
            student_id__in=ids, date=selected_date).values_list('student_id', 'status'))

    # مربعات الحضور لآخر 4 أسابيع (أسبوع لكل صندوق) بجانب كل طالب
    hist_by = (_attendance_history(Attendance, {'student__circle_id': circle['id']}, ids, today)
               if (ids and circle) else {})

    rows = []
    for st in students:
        last = last_by.get(st.id)
        rows.append({
            'student': st,
            'status': attendance_by.get(st.id, ''),
            'last': last,
            'last_page': (last.last_page if last else None),
            'birth_date': st.birth_date,
            'last_days_ago': (today - last.date).days if last else None,
            'items': day_by.get(st.id, []),
            'history': hist_by.get(st.id),
        })

    counts = {
        'present': sum(1 for r in rows if r['status'] == 'present'),
        'late': sum(1 for r in rows if r['status'] == 'late'),
        'excused': sum(1 for r in rows if r['status'] == 'excused'),
        'absent': sum(1 for r in rows if r['status'] == 'absent'),
    }

    # الحلقة تبقى باسم أستاذها حتى مع وجود بديل مؤقت
    day_teacher = circle_obj.teacher_on(selected_date) if circle_obj else None
    teacher_status = ''
    if day_teacher:
        ta = TeacherAttendance.objects.filter(teacher=day_teacher, circle_id=circle['id'], date=selected_date).first()
        teacher_status = ta.status if ta else ''

    # أول صفحة غير مسمّعة لكل طالب: من آخر صفحة في **حفظه** (المراجعة لا تُحسب)،
    # فلا يُدخل في «حفظ جديد» صفحة سمّعها سابقاً.
    last_new = dict(Recitation.objects.filter(student_id__in=ids, kind='new').exclude(partner_role='listener')
                    .order_by().values('student_id').annotate(m=Max('to_page'))
                    .values_list('student_id', 'm')) if ids else {}
    unrecited = {}
    for sid, m in last_new.items():
        unrecited[sid] = min(quran.LAST_PAGE, (m or 0) + 1)

    # زملاء الحلقة: قائمة «يسرد مع الطالب» (طالب آخر في نفس الحلقة)
    # «يسرد مع»: أي طالب نشط **من أي حلقة** — لا يُشترط أن يكونا في حلقة واحدة.
    # نُظهر اسم حلقته في القائمة ليُميَّز بين المتشابهين.
    partners = [{'id': r[0], 'name': r[1], 'circle': r[2] or 'قائمة الانتظار'}
                for r in Student.objects.active()
                .filter(circle__isnull=False, parked_at__isnull=True)
                .order_by('circle__name', 'name')
                .values_list('id', 'name', 'circle__name')]

    overview = _circles_overview(request.user)   # بطاقات الحلقات + الإحصائيات (حلقات الأستاذ فقط)
    return render(request, 'halaqat/recitation.html', {
        'active_nav': 'recitation',
        **overview,
        'circles': circles, 'circle': circle, 'prev_circle': prev_circle, 'next_circle': next_circle,
        'rows': rows,
        'counts': counts,
        'teacher': day_teacher,
        'teacher_is_substitute': circle_obj.is_substituted_on(selected_date) if circle_obj else False,
        'teacher_status': teacher_status,
        'heard': sum(1 for r in rows if r['items']),
        'remaining': sum(1 for r in rows if not r['items']),
        'selected_date': selected_date, 'today': today,
        'surahs': quran.surahs_for_js(),
        'kinds': Recitation.KIND_CHOICES, 'grades': Recitation.GRADE_CHOICES,
        'counter_fields': [('naqarat', 'النقرات'), ('raddat', 'الردّات')],
        'status_choices': Attendance.STATUS_CHOICES,
        'circle_rows_json': [{'id': r['student'].id, 'name': r['student'].name,
                              'last_page': r['last_page'],
                              'birth': r['birth_date'].isoformat() if r['birth_date'] else None,
                              'last_on': r['last'].date.isoformat() if r['last'] else None}
                             for r in rows],
        'unrecited_first': unrecited,
        'partners': partners,
        'last_page': quran.LAST_PAGE,
        'surah_mode_first': quran.SURAH_MODE_FIRST,
        'surah_choices': quran.surah_choices_for_js(),
        'circle_json': {'id': circle['id'], 'name': circle['name'],
                        'teacher': day_teacher.name if day_teacher else ''} if circle else None,
    })


@login_required
def recitation_student_info(request, student_id):
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    if not can_use_student(request.user, student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    return JsonResponse(_recitation_payload(student, _parse_iso(request.GET.get('date'))))


@login_required
@require_POST
def recitation_add(request, student_id):
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    if not can_use_student(request.user, student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    # منع التكرار عند إعادة إرسال العمليات المحفوظة دون اتصال (client_uid يصنعه المتصفح)
    uid = (request.POST.get('client_uid') or '').strip()[:60]
    if uid and student.recitations.filter(notes__startswith='[uid:' + uid + ']').exists():
        return JsonResponse(_recitation_payload(student, _parse_iso(request.POST.get('ctx_date'))))
    data, err = _parse_recitation_post(request, student=student)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)
    if uid:
        data['notes'] = ('[uid:' + uid + '] ' + data.get('notes', ''))[:255]

    partner = data.get('partner')
    data['partner_role'] = 'reciter' if partner else ''
    with transaction.atomic():
        rec = Recitation.objects.create(student=student, **data)
        # السرد يُسجَّل **للطالبين**: للطالب سجلٌ بصفته سارداً، وللطالب الآخر سجلٌ بصفته
        # مُسرداً له — فيظهر في تاريخ كلٍّ منهما أنه سرد مع الآخر.
        # (لا يُنشأ للزميل سجل إذا كانت هذه مراجعةً/تكراراً لعملية سابقة بنفس uid.)
        if partner:
            twin_notes = f'سرد مع {student.name}'[:255]
            twin = Recitation.objects.create(
                student=partner,
                date=data['date'], kind=data['kind'], grade=data.get('grade', ''),
                mode=data['mode'], from_page=data['from_page'], to_page=data['to_page'],
                surah=data.get('surah'),
                from_surah=data['from_surah'], from_ayah=data['from_ayah'],
                to_surah=data['to_surah'], to_ayah=data['to_ayah'], fraction=data.get('fraction'),
                partner=student, partner_name=student.name[:150],
                partner_role='listener', notes=twin_notes,
            )
            rec.pair_sibling_id, twin.pair_sibling_id = twin.pk, rec.pk
            rec.save(update_fields=['pair_sibling'])
            twin.save(update_fields=['pair_sibling'])
    return JsonResponse(_recitation_payload(student, _parse_iso(request.POST.get('ctx_date'))))


_SHARED_RECITATION_FIELDS = ('date', 'kind', 'mode', 'from_page', 'to_page', 'surah',
                             'from_surah', 'from_ayah', 'to_surah', 'to_ayah', 'fraction')


def _apply_recitation_update(rec, data, partner_sent):
    """
    يطبّق التعديل ويُبقي شقّي السرد متطابقين. الدور (سارد/مستمع) لا يتغيّر.
    partner_sent=False (لم يُرسل الحقل أصلاً) ⇒ يبقى الزميل كما هو.
    """
    data = dict(data)
    partner, name = data.pop('partner'), data.pop('partner_name')
    twin = _twin_of(rec)
    # تحويل سرد من «مراجعة» إلى نوع آخر يُنهي السرد، ولو لم يُرسل العميل partner_id
    if data['kind'] != 'review' and rec.kind == 'review' and rec.partner_id and partner is None:
        partner_sent = True
    with transaction.atomic():
        changed = partner_sent and (partner.id if partner else None) != rec.partner_id
        for key, value in data.items():
            setattr(rec, key, value)
        if changed:
            if twin:
                twin.delete()
                twin = None
            rec.pair_sibling = None
            rec.partner, rec.partner_name = partner, name
            rec.partner_role = (rec.partner_role or 'reciter') if partner else ''
        rec.save()
        shared = {key: data[key] for key in _SHARED_RECITATION_FIELDS}
        if twin:
            for key, value in shared.items():
                setattr(twin, key, value)
            twin.save(update_fields=list(shared))
        elif changed and partner:
            listener = rec.partner_role == 'reciter'
            twin = Recitation.objects.create(
                student=partner, partner=rec.student, partner_name=rec.student.name[:150],
                partner_role='listener' if listener else 'reciter',
                grade=rec.grade, notes=f'سرد مع {rec.student.name}'[:255],
                pair_sibling=rec, **shared)
            rec.pair_sibling = twin
            rec.save(update_fields=['pair_sibling'])


@login_required
@require_POST
def recitation_update(request, rec_id):
    """
    تعديل سجل تسميع. إن كان سرداً بين طالبين، تُحدَّث **نسخة الطالب الآخر** أيضاً
    (الصفحات/النوع/التاريخ) لتبقى القصّتان متطابقتين.
    """
    rec = get_object_or_404(Recitation.objects.select_related('student', 'student__circle'), pk=rec_id)
    if not can_use_student(request.user, rec.student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    data, err = _parse_recitation_post(request, existing=rec)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)
    if data['partner'] is not None and data['partner'].id == rec.student_id:
        return JsonResponse({'ok': False, 'error': 'لا يمكن أن يسرد الطالب مع نفسه'}, status=400)
    _apply_recitation_update(rec, data, partner_sent='partner_id' in request.POST)
    return JsonResponse(_recitation_payload(rec.student, _parse_iso(request.POST.get('ctx_date'))))


@login_required
@require_POST
def recitation_delete(request, rec_id):
    """
    حذف سجل تسميع. إن كان **سرداً بين طالبين** حُذف شقّا السرد معاً:
    حذف سجل أحدهما لا يترك في تاريخ الآخر سجلاً معلّقاً بلا نظير.
    """
    rec = get_object_or_404(Recitation.objects.select_related('student', 'student__circle'), pk=rec_id)
    if not can_use_student(request.user, rec.student):
        return JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    student = rec.student
    twin = _twin_of(rec)
    _log_admin_action(
        request,
        f'🗑 حذف تسميع {student.name}: {rec.range_display} بتاريخ {rec.date}'
        + (f' (+ سرد الزميل {twin.student.name})' if twin else ''))
    with transaction.atomic():
        if twin:
            # فكّ الترابط أولاً (SET_NULL) ثم حذف الشقّين — وإلا أعاد SET_NULL أحدهما حيّاً
            Recitation.objects.filter(pk__in=(rec.pk, twin.pk)).update(pair_sibling=None)
            twin.delete()
        rec.delete()
    return JsonResponse(_recitation_payload(student, _parse_iso(request.POST.get('ctx_date'))))


# ============================================================
#  المساعد الإحصائي (ذكاء اصطناعي): سؤال بالعربية ⇒ جدول + تصدير Excel / PDF
#  النموذج يحوّل السؤال إلى مواصفة منظّمة فقط؛ التنفيذ بمحرّك الإحصائيات نفسه (راجع ai_query.py).
# ============================================================

_assistant_log_ = logging.getLogger('halaqat.assistant')


def _assistant_log(request, question, spec, via, rows, ok, error=''):
    try:
        user = request.user.get_username()[:150]
        spec_json = ai_query.spec_to_json(spec) if spec else ''
        if via == 'manual' and spec_json:                # إعادة تشغيل مطابقة لآخر استعلام لا تُسجَّل مرة ثانية
            last = AssistantQuery.objects.filter(user=user).order_by('-id').values_list('spec', flat=True)[:1]
            if list(last) == [spec_json]:
                return
        AssistantQuery.objects.create(
            user=user, question=(question or '')[:500],
            spec=spec_json, via=via, rows=rows, ok=ok, error=(error or '')[:255])
    except Exception:                                   # السجل لا يجب أن يعطّل الإجابة
        _assistant_log_.exception('تعذّر حفظ سجل سؤال المساعد')


def _assistant_spec_from_post(request):
    raw = request.POST.get('spec', '')
    if not raw or len(raw) > 20000:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


@admin_account_required
def stats_assistant_page(request):
    circles = [{'id': c['id'], 'name': c['name']} for c in cache_utils.circles()]
    history = [{
        'id': h.id, 'question': h.question, 'spec': h.spec, 'via': h.via, 'ok': h.ok,
        'when': timezone.localtime(h.created_at).strftime('%Y-%m-%d %H:%M'),
    } for h in AssistantQuery.objects.filter(user=request.user.get_username()).order_by('-created_at', '-id')[:12] if h.spec]
    return render(request, 'halaqat/stats_assistant.html', {
        'active_nav': 'stats',
        'ai_enabled': bool(AISettings.load().effective_key()),
        'meta': ai_query.ui_meta(circles),
        'examples': ai_query.EXAMPLES,
        'history': history,
    })


def _assistant_execute(request, spec, warnings, question, via, extra=None, explain=None):
    """ينفّذ مواصفة منظَّفة (stats أو query) ويسجّلها ويعيد الرد. `explain` = إعدادات المزوّد لصياغة الجواب النصي."""
    try:
        result = ai_query.run_any(spec)
    except Exception:
        _assistant_log_.exception('فشل تنفيذ استعلام المساعد: %s', spec)
        _assistant_log(request, question, spec, via, 0, False, 'خطأ أثناء التنفيذ')
        return JsonResponse({'ok': False, 'error': 'تعذّر تنفيذ الاستعلام. جرّب تبسيط السؤال أو إعادة صياغته.'}, status=500)
    if explain:
        text = ai_query.narrate(question, result, explain['api_key'], explain['model'], base_url=explain['base_url'])
        if text:
            result['answer_text'] = text
    _assistant_log(request, question, spec, via, result['row_count'], True)
    payload = {'ok': True, 'spec': spec, 'result': result, 'warnings': warnings}
    payload.update(extra or {})
    return JsonResponse(payload)


def _assistant_run_response(request, raw, question, via):
    today = timezone.localdate()
    try:
        spec, warnings, _errors = ai_query.validate_any(raw, cache_utils.circles(), today)
    except Exception:
        _assistant_log_.exception('تعذّر التحقق من مواصفة المساعد')
        return JsonResponse({'ok': False, 'error': 'مواصفة غير صالحة'}, status=400)
    if spec is None:
        return JsonResponse({'ok': False, 'error': '؛ '.join(warnings[:2]) or 'مواصفة غير صالحة'}, status=400)
    return _assistant_execute(request, spec, warnings, question, via)


@admin_account_required
@require_POST
def stats_assistant_ask(request):
    """سؤال بالذكاء الاصطناعي: السؤال ⇒ مواصفة ⇒ جدول (النموذج لا يرى أي بيانات طلاب)."""
    question = (request.POST.get('question') or '').strip()
    if not question:
        return JsonResponse({'ok': False, 'error': 'اكتب سؤالك أولاً'}, status=400)
    if len(question) > 500:
        return JsonResponse({'ok': False, 'error': 'السؤال طويل (الحد 500 حرف)'}, status=400)
    ai_cfg = AISettings.load()
    api_key = ai_cfg.effective_key()
    if not api_key:
        return JsonResponse({'ok': False, 'code': 'no_key',
                             'error': 'ميزة السؤال بالذكاء الاصطناعي غير مفعّلة (لم يُضبط مفتاح Gemini). '
                                      'أضف المتغيّر البيئي AI_API_URL (رابط الـ API بمفتاحه) أو GEMINI_API_KEY في إعدادات الخادم، أو استخدم «بناء يدوي».'}, status=503)
    limit = getattr(settings, 'ASSISTANT_RATE_LIMIT_PER_HOUR', 30)
    if not cache_utils.rate_limit(f'assistant:{request.user.get_username()}', limit):
        return JsonResponse({'ok': False, 'code': 'rate',
                             'error': f'بلغتَ الحد ({limit} سؤالاً في الساعة). جرّب لاحقاً أو استخدم «بناء يدوي».'}, status=429)
    circles = cache_utils.circles()
    names = [c['name'] for c in circles]
    today = timezone.localdate()
    try:
        raw = ai_query.ask_llm(question, today, names, api_key, ai_cfg.effective_model(),
                               base_url=ai_cfg.effective_base_url(),
                               prompt=ai_cfg.prompt_for(today, names, ai_query._WEEKDAYS[today.weekday()]))
    except ai_query.AssistantError as e:
        _assistant_log(request, question, None, 'ai', 0, False, e.message)
        return JsonResponse({'ok': False, 'code': e.code, 'error': e.message}, status=502 if e.code in ('network', 'api') else 400)
    model, base_url = ai_cfg.effective_model(), ai_cfg.effective_base_url()
    kind = ai_query.classify(raw)
    assumptions = str(raw.get('assumptions') or '').strip()[:300] if isinstance(raw.get('assumptions'), str) else ''

    if kind == 'unsupported':
        reason = str(raw.get('reason') or 'هذا الطلب خارج ما يستطيع المساعد تنفيذه (قراءة وتحليل بيانات النظام فقط).')[:200]
        _assistant_log(request, question, None, 'ai', 0, False, reason)
        return JsonResponse({'ok': False, 'code': 'unsupported', 'error': reason})

    if kind == 'clarify':
        ask = str(raw.get('clarify_question') or '').strip()[:200]
        options = raw.get('clarify_options') if isinstance(raw.get('clarify_options'), list) else []
        options = [str(o).strip()[:80] for o in options if str(o).strip()][:4]
        if ask:
            _assistant_log(request, question, None, 'ai', 0, False, 'توضيح: ' + ask)
            return JsonResponse({'ok': True, 'kind': 'clarify', 'clarify': {'question': ask, 'options': options}})

    if kind == 'text':
        text = str(raw.get('text') or '').strip()[:1500]
        if text:
            _assistant_log(request, question, None, 'ai', 0, True)
            result = {'title': str(raw.get('title') or 'الجواب').strip()[:80] or 'الجواب', 'view': 'text', 'mode': 'text',
                      'answer_text': text, 'understood': '', 'columns': [], 'rows': [], 'summary': None,
                      'row_count': 0, 'truncated': False, 'period': ['', ''], 'notes': []}
            return JsonResponse({'ok': True, 'kind': 'text', 'spec': None, 'result': result, 'warnings': [],
                                 'assumptions': assumptions})

    if kind in ('clarify', 'text'):                    # ردّ فارغ المحتوى: لا نُنفّذ استعلاماً افتراضياً بصمت
        _assistant_log(request, question, None, 'ai', 0, False, 'ردّ غير مفهوم من النموذج')
        return JsonResponse({'ok': False, 'code': 'invalid',
                             'error': 'لم أفهم السؤال بما يكفي. جرّب صياغة أخرى أو اذكر ما تريد بوضوح.'}, status=400)

    # stats / query: تحقق، وإن كان فيه ما يغيّر المعنى تُعاد محاولة واحدة بعد إرسال الأخطاء للنموذج
    try:
        spec, warnings, errors = ai_query.validate_any(raw, circles, today)
    except Exception:
        _assistant_log_.exception('تعذّر التحقق من مواصفة المساعد')
        return JsonResponse({'ok': False, 'error': 'مواصفة غير صالحة'}, status=400)
    if errors or spec is None:
        try:
            retry = ai_query.ask_llm(ai_query.repair_question(question, raw, errors or warnings), today, names, api_key,
                                     model, base_url=base_url,
                                     prompt=ai_cfg.prompt_for(today, names, ai_query._WEEKDAYS[today.weekday()]))
        except ai_query.AssistantError:
            retry = None
        if retry is not None and ai_query.classify(retry) in ('stats', 'query'):
            spec2, warnings2, errors2 = ai_query.validate_any(retry, circles, today)
            if spec2 is not None and (spec is None or len(errors2) <= len(errors)):
                raw, spec, warnings, errors = retry, spec2, warnings2, errors2
                assumptions = str(raw.get('assumptions') or '').strip()[:300] if isinstance(raw.get('assumptions'), str) else ''
    if spec is None:
        reason = '؛ '.join(warnings[:2]) or 'تعذّر فهم السؤال'
        _assistant_log(request, question, None, 'ai', 0, False, reason[:250])
        return JsonResponse({'ok': False, 'code': 'invalid',
                             'error': f'لم أستطع بناء استعلام من سؤالك ({reason}). جرّب صياغة أخرى أو اذكر الكيان بوضوح.'},
                            status=400)
    explain = None
    if raw.get('explain') is True and getattr(settings, 'ASSISTANT_NARRATE', True):
        explain = {'api_key': api_key, 'model': model, 'base_url': base_url}
    return _assistant_execute(request, spec, warnings, question, 'ai',
                              extra={'assumptions': assumptions} if assumptions else None, explain=explain)


@admin_account_required
@require_POST
def stats_assistant_run(request):
    """تشغيل مواصفة (من «تعديل التفسير» أو من سجل الأسئلة) دون أي استدعاء للذكاء الاصطناعي."""
    data = _assistant_spec_from_post(request)
    if data is None:
        return JsonResponse({'ok': False, 'error': 'مواصفة غير صالحة'}, status=400)
    return _assistant_run_response(request, data, '', 'manual')


@admin_account_required
@require_POST
def stats_assistant_export(request, fmt):
    """تصدير نتيجة المواصفة نفسها إلى Excel أو PDF (تُعاد المعالجة فتتطابق مع الجدول المعروض)."""
    from django.http import Http404
    from urllib.parse import quote
    if fmt not in ('xlsx', 'pdf'):
        raise Http404
    data = _assistant_spec_from_post(request)
    if data is None:
        return HttpResponse('مواصفة غير صالحة', status=400)
    try:
        spec, _warnings, _errors = ai_query.validate_any(data, cache_utils.circles(), timezone.localdate())
        if spec is None:
            return HttpResponse('مواصفة غير صالحة', status=400)
        result = ai_query.run_any(spec)
    except Exception:
        _assistant_log_.exception('فشل تصدير نتيجة المساعد')
        return HttpResponse('تعذّر تنفيذ الاستعلام للتصدير', status=500)
    stamp = timezone.localtime().strftime('%Y%m%d_%H%M')
    if fmt == 'xlsx':
        content, ctype = ai_export.build_xlsx(result), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    else:
        from .pdf_reports import build_table_pdf
        content, ctype = build_table_pdf(result), 'application/pdf'
    response = HttpResponse(content, content_type=ctype)
    response['Content-Disposition'] = (f'attachment; filename="masjid_taha_stats_{stamp}.{fmt}"; '
                                       f"filename*=UTF-8''{quote(result['title'])}_{stamp}.{fmt}")
    return response


def assistant_failure_rows(days=90, limit=100):
    """
    الأسئلة التي لم يستطع المساعد الإجابة عنها (مرفوضة/تحتاج توضيحاً/فشلت)، مجمَّعة بنص السؤال بعد توحيد الهمزات
    ومرتَّبة بالتكرار — هي قائمة ما ينقص السجلّ (كيان أو حقل أو صيغة) في ai_entities.py.
    """
    since = timezone.now() - datetime.timedelta(days=days)
    groups = {}
    for h in (AssistantQuery.objects.filter(ok=False, created_at__gte=since).exclude(question='')
              .order_by('-created_at', '-id')[:3000]):
        key = ai_query.norm_ar(h.question)
        g = groups.setdefault(key, {'question': h.question, 'count': 0, 'users': set(), 'last': h.created_at,
                                    'error': h.error})
        g['count'] += 1
        g['users'].add(h.user)
    ordered = sorted(groups.values(), key=lambda g: (-g['count'], -g['last'].timestamp()))[:limit]
    return [{'question': g['question'], 'count': g['count'], 'users': len(g['users']), 'error': g['error'],
             'last': timezone.localtime(g['last']).strftime('%Y-%m-%d %H:%M')} for g in ordered]


@admin_account_required
def stats_assistant_failures(request):
    """صفحة «أسئلة لم يُجَب عنها»: ما يسأله المستخدمون ولا يجيده المساعد بعد، مرتَّباً بالتكرار."""
    return render(request, 'halaqat/stats_assistant_failures.html', {
        'active_nav': 'stats', 'rows': assistant_failure_rows(),
    })


# ── المفصولون: سجلات محفوظة خارج الحلقات، تنتظر العودة ──────────────────────
@admin_account_required
def withdrawn_students_page(request):
    """
    صفحة «المفصولون»: كل طالب أُوقف عن الحلقة (بدل حذفه). سجله وحضوره وتسميعه
    محفوظ، ويظهر هنا لإعادته إلى حلقة عند عودته.
    """
    from .quran import page_of
    q = (request.GET.get('q') or '').strip()
    qs = Student.objects.withdrawn().select_related('circle').order_by('-withdrawn_at', 'name')
    if q:
        qs = qs.filter(name__icontains=q)

    rows = []
    for s in qs:
        rec = s.recitations.exclude(partner_role='listener').order_by('-date', '-id').values_list('date', 'to_page', 'to_surah', 'to_ayah').first()
        last_page = None
        if rec:
            try:
                last_page = rec[1] or page_of(rec[2], rec[3])
            except Exception:
                last_page = rec[1]
        rows.append({
            'student': s,
            'last_page': last_page,
            'last_date': rec[0] if rec else None,
            'attendance': s.attendance_records.count(),
            'withdrawn_on': timezone.localtime(s.withdrawn_at).date() if s.withdrawn_at else None,
        })

    # قائمة الانتظار: مسجَّلون بكل بياناتهم، بلا حلقة، ولا سجلات حضور/غياب لهم.
    waiting_qs = Student.objects.waiting().prefetch_related('extra_phones').order_by('waiting_since', 'name')
    if q:
        waiting_qs = waiting_qs.filter(name__icontains=q)
    waiting_rows = [{'student': w,
                     'since': timezone.localtime(w.waiting_since).date() if w.waiting_since else None,
                     'birth_date': w.birth_date, 'phone': w.phone, 'notes': w.notes}
                    for w in waiting_qs]

    return render(request, 'halaqat/withdrawn_students.html', {
        'rows': rows,
        'waiting_rows': waiting_rows,
        'circles': cache_utils.circles(),
        'q': q,
        'total': len(rows),
        'all_withdrawn': Student.objects.withdrawn().count(),
        'total_waiting': Student.objects.waiting().count(),
        'withdrawn_url': reverse('withdrawn_students'),
        'active_nav': 'withdrawn',
    })


@admin_account_required
@require_POST
def withdrawn_student_reinstate(request):
    """إعادة طالب مفصول: يُمسح ختم الفصل ويُسند لحلقة (circle_id أو park للحاوية)."""
    student_id = _pk_or_none(request.POST.get('student_id'))
    if not student_id:
        return JsonResponse({'ok': False, 'error': 'معرّف غير صالح'}, status=400)

    student = Student.objects.filter(pk=student_id, withdrawn_at__isnull=False).first()
    if not student:
        return JsonResponse({'ok': False, 'error': 'طالب غير موجود أو غير مفصول'}, status=404)

    raw_circle = (request.POST.get('circle_id') or '').strip()
    circle = None
    park = raw_circle == 'park' or raw_circle == ''
    if not park:
        circle = Circle.objects.filter(pk=_pk_or_none(raw_circle)).first()
        if not circle:
            return JsonResponse({'ok': False, 'error': 'الحلقة غير موجودة'}, status=404)

    student.reinstate(circle=circle)
    if park:
        Student.objects.filter(pk=student.id).update(parked_at=timezone.now())
        cache_utils.invalidate_reference()   # update() لا يُطلق post_save
        cache_utils.invalidate_stats()

    _log_admin_action(
        request,
        f'↩️ إعادة طالب مفصول: {student.name} → '
        + ('الحاوية الفارغة' if park else circle.name),
    )
    return JsonResponse({'ok': True, 'student_id': student.id,
                         'circle_id': 'park' if park else circle.id})


# ── قائمة الانتظار: تسجيل طالب بكل بياناته قبل إسناده لحلقة ──────────────────
@admin_account_required
@require_POST
def waiting_student_add(request):
    """
    تسجيل طالب في **قائمة الانتظار**: كل بياناته (الاسم، الهاتف، تاريخ الميلاد، ملاحظات)
    تُحفظ، لكنه بلا حلقة — فلا سجلات حضور ولا غياب، ولا يظهر مع الحلقات.
    يُسحب إلى حلقة من لوحة الفرز، أو يُفصل، أو يُعاد إلى القائمة.
    """
    name = (request.POST.get('name') or '').strip()[:150]
    if not name:
        return JsonResponse({'ok': False, 'error': 'اسم الطالب مطلوب'}, status=400)

    try:
        birth = _birth_from_input(request.POST.get('birth_date'))
    except ValueError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)

    student = Student.objects.create(
        name=name,
        phone=(request.POST.get('phone') or '').strip()[:20],
        notes=(request.POST.get('notes') or '').strip()[:255],
        birth_date=birth,
        circle=None,
        waiting_since=timezone.now(),
    )
    _log_admin_action(request, f'⏳ تسجيل في قائمة الانتظار: {name}')
    return JsonResponse({'ok': True, 'student': {
        'id': student.id, 'name': student.name,
        'birth_date': birth.isoformat() if birth else None,
        'phone': student.phone, 'notes': student.notes,
        'waiting_since': timezone.localtime(student.waiting_since).date().isoformat(),
        'waiting': True,
    }, 'total_waiting': Student.objects.waiting().count()})


@admin_account_required
@require_POST
def waiting_student_move(request):
    """
    من قائمة الانتظار إلى حلقة: أول سجل حضور له يبدأ من يوم الانضمام (لا سجلات سابقة).
      student_id + circle_id
    """
    student = Student.objects.filter(pk=_pk_or_none(request.POST.get('student_id')),
                                     withdrawn_at__isnull=True).first()
    if not student:
        return JsonResponse({'ok': False, 'error': 'طالب غير موجود'}, status=404)
    circle = Circle.objects.filter(pk=_pk_or_none(request.POST.get('circle_id'))).first()
    if not circle:
        return JsonResponse({'ok': False, 'error': 'الحلقة غير موجودة'}, status=404)

    was_waiting = student.is_waiting
    student.join_circle(circle)
    _log_admin_action(request, f'{"⏳→" if was_waiting else "↪"} {student.name}: '
                               f'{"من قائمة الانتظار " if was_waiting else ""}إلى «{circle.name}»')
    return JsonResponse({'ok': True, 'student_id': student.id, 'circle_id': circle.id,
                         'circle_name': circle.name,
                         'total_waiting': Student.objects.waiting().count()})


# ── تصدير لوحة الفرز: ورقة «كامل الحلقات» PDF وجدول Excel ──────────────────
def _sort_export_data():
    """يبني بيانات التصدير من نفس مصادر لوحة الفرز (حلقات + انتظار + مفصولون)."""
    from .quran import page_of
    from django.db.models import Max

    circles = cache_utils.circles()
    last = {}
    for sid, date, to_page, ts, ta in (Recitation.objects.exclude(partner_role='listener').order_by()
            .values_list('student_id', 'date', 'to_page', 'to_surah', 'to_ayah')):
        cur = last.get(sid)
        if cur is None or date > cur[0]:
            last[sid] = (date, to_page, ts, ta)

    today = timezone.localdate()
    active = (Student.objects.active()
              .filter(parked_at__isnull=True, circle__isnull=False)
              .select_related('circle')
              .order_by('circle__display_order', 'circle__name', 'name'))
    by_circle = {}
    for s in active:
        rec = last.get(s.id)
        page = None
        if rec:
            try:
                page = rec[1] or page_of(rec[2], rec[3])
            except Exception:
                page = rec[1]
        by_circle.setdefault(s.circle_id, []).append({
            'name': s.name,
            'page': page,
            'birth_year': s.birth_date.year if s.birth_date else None,
            'state': '' if rec else 'لم يُسمَّع بعد',
        })

    circle_rows = []
    for c in Circle.objects.select_related('teacher', 'substitute_teacher') \
            .order_by('display_order', 'name'):
        students = by_circle.get(c.id, [])
        teacher = c.teacher_on(today)
        circle_rows.append({
            'name': c.name,
            'teacher': teacher.name if teacher else '',
            'count': len(students),
            'students': students,
        })

    waiting = [{'name': s.name, 'since': (timezone.localtime(s.waiting_since).date().isoformat()
                                          if s.waiting_since else ''),
                'phone': s.phone or '', 'notes': s.notes or ''}
               for s in Student.objects.waiting().order_by('waiting_since', 'name')]

    withdrawn = []
    for s in Student.objects.withdrawn().order_by('-withdrawn_at', 'name'):
        withdrawn.append({
            'name': s.name,
            'since': timezone.localtime(s.withdrawn_at).date().isoformat() if s.withdrawn_at else '',
            'attendance': s.attendance_records.count(),
        })

    return {
        'circles': circle_rows,
        'waiting': waiting,
        'withdrawn': withdrawn,
        'total': active.count(),
        'date': today,
    }


@admin_account_required
def sort_students_export(request, fmt):
    """تنزيل لوحة الفرز كاملة: pdf («كامل الحلقات») أو xlsx (جدول)."""
    from urllib.parse import quote
    data = _sort_export_data()
    stamp = timezone.localdate().strftime('%Y-%m-%d')
    if fmt == 'pdf':
        from .pdf_reports import build_sort_pdf
        content, ctype, ext = build_sort_pdf(data), 'application/pdf', 'pdf'
        name = 'كامل الحلقات'
    elif fmt in ('xlsx', 'excel'):
        from .pdf_reports import sort_xlsx
        content = sort_xlsx(data)
        ctype = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        ext, name = 'xlsx', 'جدول الحلقات'
    elif fmt == 'table-pdf':
        # جدول واحد مصفوف: اسم الحلقة | اسم الأستاذ | الطلاب بالترتيب
        from .pdf_reports import build_sort_table_pdf
        content, ctype, ext = build_sort_table_pdf(data), 'application/pdf', 'pdf'
        name = 'جدول الحلقات'
    elif fmt in ('table-xlsx', 'table-excel'):
        from .pdf_reports import sort_table_xlsx
        content = sort_table_xlsx(data)
        ctype = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        ext, name = 'xlsx', 'جدول الحلقات'
    else:
        return JsonResponse({'ok': False, 'error': 'صيغة غير مدعومة'}, status=400)

    _log_admin_action(request, f'⬇️ تصدير لوحة الفرز ({ext})')
    resp = HttpResponse(content, content_type=ctype)
    resp['Content-Disposition'] = (f'attachment; filename="sort_{stamp}.{ext}"; '
                                   f"filename*=UTF-8''{quote(name)}_{stamp}.{ext}")
    return resp


# ── ترتيب الحلقات بالسحب والإفلات (يضبط display_order) ────────────────────
@admin_account_required
def circles_order_page(request):
    """
    واجهة ترتيب الحلقات: بطاقة لكل حلقة تُسحب لتغيير موضعها، والرقم (1، 2، 3…)
    هو display_order — ترتيب ظهورها في كل اللوحات والقوائم.
    """
    circles = list(Circle.objects.select_related('teacher').order_by('display_order', 'name', 'id'))
    rows = []
    for i, c in enumerate(circles, 1):
        rows.append({
            'circle': c,
            'order': i,
            'students': c.students.filter(parked_at__isnull=True, withdrawn_at__isnull=True).count(),
            'teacher': c.teacher.name if c.teacher else '',
        })
    return render(request, 'halaqat/circles_order.html', {
        'rows': rows,
        'circles': circles,
        'total': len(rows),
        'active_nav': 'admin',
    })


@admin_account_required
@require_POST
def circles_reorder(request):
    """
    يحفظ الترتيب الجديد: order[] = معرّفات الحلقات بترتيبها الجديد (الأول ⇒ 1).
    يعيد الترتيب المعتمد، متجاهلاً أي معرّف حلقة محذوفة.
    """
    raw = request.POST.getlist('order[]') or request.POST.getlist('order') or []
    ids = [i for i in (_pk_or_none(x) for x in raw) if i]
    if not ids:
        return JsonResponse({'ok': False, 'error': 'لا ترتيب مُرسل'}, status=400)

    existing = list(Circle.objects.filter(id__in=ids).values_list('id', flat=True))
    # الحلقات التي لم تُرسل تبقى بعد المُرسلة بترتيبها الحالي (لا تُفقد)
    rest = list(Circle.objects.exclude(id__in=existing)
                .order_by('display_order', 'name', 'id').values_list('id', flat=True))
    ordered = [i for i in ids if i in existing] + rest

    with transaction.atomic():
        for pos, cid in enumerate(ordered, 1):
            Circle.objects.filter(pk=cid).update(display_order=pos)
    cache_utils.invalidate_reference()    # قوائم الحلقات تأتي من الكاش — نُبطله ليظهر الترتيب فوراً

    _log_admin_action(request, '↕️ إعادة ترتيب الحلقات: ' +
                      ' ← '.join(Circle.objects.filter(pk__in=ordered[:6])
                                 .order_by('display_order').values_list('name', flat=True)))
    return JsonResponse({'ok': True, 'order': ordered,
                         'names': list(Circle.objects.filter(pk__in=ordered)
                                       .order_by('display_order').values_list('name', flat=True))})


# ══════════════════════════════════════════════════════════════
#  ربط حسابات الأساتذة: لكل أستاذ حساب يرى حلقاته فقط
# ══════════════════════════════════════════════════════════════

@superuser_required
def teacher_accounts_page(request):
    """
    «ربط حسابات الأساتذة»: إنشاء/ربط/فكّ حساب دخول لكل أستاذ.

    الغرض: عند دخول الأستاذ بحسابه يرى **حلقاته هو فقط** — في الرئيسية والدورات
    القرآنية والإحصاءات وصفحات الحلقات. المدير العام يبقى يرى كل الحلقات والحسابات.
    """
    from django.contrib.auth.models import User
    from .models import TeacherAccount

    if request.method == 'POST':
        action = request.POST.get('action') or ''
        if action == 'create':
            teacher = Teacher.objects.filter(pk=_pk_or_none(request.POST.get('teacher_id'))).first()
            username = (request.POST.get('username') or '').strip()
            password = request.POST.get('password') or ''
            if not teacher:
                messages.error(request, 'اختر الأستاذ أولاً.')
            elif not username or not password:
                messages.error(request, 'اسم المستخدم وكلمة المرور مطلوبان.')
            elif User.objects.filter(username=username).exists():
                messages.error(request, f'اسم المستخدم «{username}» مستخدم بالفعل.')
            elif TeacherAccount.objects.filter(teacher=teacher).exists():
                messages.error(request, f'للأستاذ «{teacher.name}» حساب مربوط بالفعل — افكّ الربط أولاً.')
            else:
                from django.contrib.auth.models import Group
                user = User.objects.create_user(username=username, password=password)
                group, _ = Group.objects.get_or_create(name=TEACHER_GROUP)
                user.groups.add(group)
                TeacherAccount.objects.create(user=user, teacher=teacher)
                messages.success(request, f'أُنشئ حساب «{username}» للأستاذ «{teacher.name}» — يرى حلقاته فقط.')
                _log_admin_action(request, f'👤 حساب أستاذ جديد: {username} ← {teacher.name}')
        elif action == 'link':
            user = User.objects.filter(pk=_pk_or_none(request.POST.get('user_id'))).first()
            teacher = Teacher.objects.filter(pk=_pk_or_none(request.POST.get('teacher_id'))).first()
            if not (user and teacher):
                messages.error(request, 'اختر الحساب والأستاذ.')
            elif user.is_superuser:
                messages.error(request, 'حساب المدير العام يرى كل الحلقات ولا يُربط بأستاذ.')
            elif TeacherAccount.objects.filter(user=user).exists():
                messages.error(request, 'هذا الحساب مربوط بأستاذ بالفعل — افكّ الربط أولاً.')
            elif TeacherAccount.objects.filter(teacher=teacher).exists():
                messages.error(request, f'للأستاذ «{teacher.name}» حساب مربوط بالفعل.')
            else:
                from django.contrib.auth.models import Group
                group, _ = Group.objects.get_or_create(name=TEACHER_GROUP)
                user.groups.add(group)
                TeacherAccount.objects.create(user=user, teacher=teacher)
                messages.success(request, f'تم ربط «{user.get_username()}» بالأستاذ «{teacher.name}».')
                _log_admin_action(request, f'🔗 ربط حساب: {user.get_username()} ← {teacher.name}')
        elif action == 'unlink':
            acc = TeacherAccount.objects.filter(pk=_pk_or_none(request.POST.get('account_id'))).first()
            if acc:
                who, name = acc.user.get_username(), acc.teacher.name
                from django.contrib.auth.models import Group
                group, _ = Group.objects.get_or_create(name=TEACHER_GROUP)
                acc.user.groups.add(group)
                acc.delete()
                messages.success(request, f'فُكّ ربط «{who}» عن «{name}»؛ يبقى الحساب بلا وصول حتى إعادة ربطه.')
                _log_admin_action(request, f'✂️ فكّ ربط حساب: {who} ← {name}')
        elif action == 'reset_password':
            acc = TeacherAccount.objects.filter(pk=_pk_or_none(request.POST.get('account_id'))).first()
            password = request.POST.get('password') or ''
            if acc and password:
                acc.user.set_password(password)
                acc.user.save(update_fields=['password'])
                messages.success(request, f'غُيّرت كلمة مرور «{acc.user.get_username()}».')
                _log_admin_action(request, f'🔑 تغيير كلمة مرور: {acc.user.get_username()}')
            else:
                messages.error(request, 'كلمة المرور مطلوبة.')
        elif action == 'toggle_sabr':
            acc = TeacherAccount.objects.filter(pk=_pk_or_none(request.POST.get('account_id'))).first()
            if acc:
                acc.can_add_sabr = not acc.can_add_sabr
                acc.save(update_fields=['can_add_sabr'])
                messages.success(request, ('مُنح «' if acc.can_add_sabr else 'سُحبت من «') + acc.user.get_username()
                                 + ('» صلاحية إضافة السبر.' if acc.can_add_sabr else '» صلاحية إضافة السبر.'))
                _log_admin_action(request, f'📝 صلاحية السبر لـ {acc.user.get_username()}: ' + ('مفعّلة' if acc.can_add_sabr else 'ملغاة'))
        elif action == 'toggle_active':
            acc = TeacherAccount.objects.filter(pk=_pk_or_none(request.POST.get('account_id'))).first()
            if acc:
                acc.user.is_active = not acc.user.is_active
                acc.user.save(update_fields=['is_active'])
                messages.success(request, 'تم ' + ('تفعيل' if acc.user.is_active else 'تعطيل')
                                 + f' حساب «{acc.user.get_username()}».')
        return redirect('teacher_accounts')

    accounts = list(TeacherAccount.objects.select_related('user', 'teacher').order_by('teacher__name'))
    linked_teacher_ids = {a.teacher_id for a in accounts}
    linked_user_ids = {a.user_id for a in accounts}
    rows = []
    for a in accounts:
        rows.append({
            'account': a, 'user': a.user, 'teacher': a.teacher,
            'circles': list(a.teacher.circles.order_by('display_order', 'name')),
            'sub_circles': list(a.teacher.substitute_circles.order_by('display_order', 'name')),
        })

    from django.contrib.auth.models import User
    free_users = (User.objects.filter(is_superuser=False).exclude(pk__in=linked_user_ids)
                  .order_by('username'))
    teachers_without = Teacher.objects.exclude(pk__in=linked_teacher_ids).order_by('name')

    return render(request, 'halaqat/teacher_accounts.html', {
        'active_nav': 'admin',
        'rows': rows,
        'teachers_without': teachers_without,
        'free_users': free_users,
        'total_accounts': len(rows),
        'total_teachers': Teacher.objects.count(),
        'total_circles': Circle.objects.count(),
    })


# ══════════════════════════════════════════════════════════════
#  أرقام الطلاب: تصدير جهات الاتصال واستيراد/تصدير Excel
# ══════════════════════════════════════════════════════════════

def _phone_targets(request):
    """
    الطلاب المستهدفون (المسنَدون لحلقة، أو حلقة محددة عبر ?circle=).
    تُستخدم في التصدير كله، فلا يخرج رقم طالب مفصول أو في قائمة الانتظار.
    """
    circle_id = _pk_or_none(request.GET.get('circle'))
    qs = Student.objects.in_circles().select_related('circle').prefetch_related('extra_phones')
    circle = None
    if circle_id:
        circle = Circle.objects.filter(pk=circle_id).first()
        if circle:
            qs = qs.filter(circle=circle)
    return qs.order_by('circle__display_order', 'circle__name', 'name'), circle


# ترتيب أعمدة ملف أرقام الطلاب؛ الأعمدة السبعة الأولى توافق الملفات القديمة.
PHONE_XLSX_HEADERS = (
    'المعرّف', 'اسم الطالب', 'الحلقة', 'الرقم الأساسي', 'رقم احتياطي ١',
    'رقم احتياطي ٢', 'ملاحظات', 'صفة الرقم الأساسي', 'صفة احتياطي ١', 'صفة احتياطي ٢',
)
PHONE_XLSX_FIELDS = (
    ('phone', 20), ('phone_alt1', 20), ('phone_alt2', 20), ('notes', 255),
    ('phone_label', 40), ('phone_alt1_label', 40), ('phone_alt2_label', 40),
)


@login_required
def phones_page(request):
    """صفحة «أرقام الطلاب»: تصدير جهات اتصال (vCard/CSV) واستيراد/تصدير Excel لتعديل الأرقام جملةً."""
    circles = scoped_circles(request.user, cache_utils.circles())
    students = (Student.objects.in_circles().select_related('circle').prefetch_related('extra_phones')
                .filter(circle_id__in=[c['id'] for c in circles] or [-1])
                .order_by('circle__display_order', 'circle__name', 'name'))
    import_count = 0
    import_report = []
    if request.method == 'POST' and 'import_phones' in request.POST:
        upload = request.FILES.get('file')
        if not upload:
            messages.error(request, 'اختر ملف Excel أولاً.')
        else:
            try:
                import_report, import_count = _import_phones_xlsx(upload, [c['id'] for c in circles])
                for updated_student in Student.objects.filter(pk__in=import_report['changed_ids']).prefetch_related('extra_phones'):
                    phones_summary = '، '.join(f'{e["number"]} ({e["label"] or "بلا صفة"})' for e in updated_student.phone_entries())
                    queue_telegram_line(f'📞 تحديث أرقام {updated_student.name} من Excel: {phones_summary or "لا أرقام"}',
                                        who=request.user.get_username())
                messages.success(request, f'تم تحديث أرقام {import_count} طالباً.')
                _log_admin_action(request, f'📥 استيراد أرقام الطلاب: {import_count} طالب')
            except Exception as exc:                     # noqa: BLE001 — رسالة واضحة للمستخدم
                messages.error(request, f'تعذّر قراءة الملف: {exc}')
        cache_utils.invalidate_reference()
        cache_utils.invalidate_stats()

    rows = [{
        'student': s,
        'phones': s.phones(),
        # الأرقام بصفاتها وصيغة واتساب الجاهزة — نفس مصدر التطبيق والـAPI
        'entries': s.phone_entries(),
        'count': len(s.phones()),
    } for s in students]

    from .group_views import group_rows
    membership_rows = {r['student'].id: r for r in group_rows([r['student'] for r in rows])}
    for row in rows:
        row['group_status'] = membership_rows[row['student'].id]

    return render(request, 'halaqat/phones.html', {
        'active_nav': 'phones',
        'rows': rows,
        'circles': circles,
        'selected_circle': _pk_or_none(request.GET.get('circle')),
        'total_students': len(rows),
        'no_phone': sum(1 for r in rows if not r['count']),
        'with_alt': sum(1 for r in rows if r['count'] > 1),
        'import_count': import_count,
        'import_report': import_report,
    })


@transaction.atomic
def _import_phones_xlsx(upload, allowed_circle_ids):
    """
    استيراد أرقام الطلاب من ملف Excel.

    الأعمدة المقروءة (بالترتيب): المعرّف | اسم الطالب | الحلقة | الرقم الأساسي |
    رقم احتياطي ١ | رقم احتياطي ٢ | ملاحظات | صفات الأرقام الثلاثة.
    تُقرأ الأعمدة من العناوين. المعرّف المقدّم يجب أن يطابق الاسم والحلقة إن وُجدا؛
    وإلا تتم المطابقة بالاسم والحلقة أو بالاسم الفريد إذا غاب المعرّف.
    تُحدَّث الأرقام والصفات والملاحظات من الخلايا غير الفارغة فقط؛ للمسح اكتب «-».
    """
    from decimal import Decimal, InvalidOperation
    from openpyxl import load_workbook
    from .excel_import import student_columns_from_header
    wb = load_workbook(upload, read_only=True, data_only=True)
    sheet_name = next((name for name in ('أرقام الطلاب', 'الطلاب') if name in wb.sheetnames), wb.sheetnames[0])
    ws = wb[sheet_name]
    header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
    cols = student_columns_from_header(header)
    if cols is None:
        wb.close()
        raise ValueError('لم يُعثر على عنواني اسم الطالب والرقم الأساسي في الملف.')

    def cell(row, i):
        v = row[i] if i is not None and i < len(row) else None
        return '' if v is None else str(v).strip()

    def clean_cell(v):
        v = (v or '').strip()
        return '' if v in ('—', '–', '') else v

    # لا يُسمح للملف بتعديل طلاب خارج حلقات المستخدم المعروضة في الصفحة.
    targets = list(Student.objects.in_circles().filter(
        circle_id__in=allowed_circle_ids).select_related('circle'))
    by_id = {s.id: s for s in targets}
    # النسخة الكاملة تحوي المفصولين والمنتظرين والحاوية: تُتخطّى أسطرهم بلا خطأ
    outside = dict((Student.objects.withdrawn() | Student.objects.filter(circle__isnull=True)
                    | Student.objects.filter(parked_at__isnull=False)).values_list('id', 'name'))
    by_name = {}
    for s in targets:
        by_name.setdefault(s.name, []).append(s)

    updated_ids, skipped, not_found = set(), 0, []
    report = []
    rows = list(ws.iter_rows(values_only=True))
    for n, row in enumerate(rows[1:], start=2):
        if not any(v is not None and str(v).strip() for v in row):
            continue
        sid_raw, name, circle_name = (cell(row, cols[key]) for key in ('xid', 'name', 'circle'))

        student = None
        if sid_raw.isdecimal() and outside.get(int(sid_raw)) == name:
            continue
        if sid_raw:
            try:
                sid_num = Decimal(sid_raw)
                sid = int(sid_num) if sid_num.is_finite() and sid_num == sid_num.to_integral_value() else None
                student = by_id.get(sid)
            except (InvalidOperation, ValueError, OverflowError):
                pass
            # لا نبحث بالاسم عندما يُقدَّم معرّف خاطئ؛ قد يكون اسماً مكرّراً.
            if student is None or (name and student.name != name) or (
                    circle_name and student.circle.name != circle_name):
                not_found.append(f'سطر {n}: المعرّف والاسم أو الحلقة غير متطابقين: «{name or sid_raw}»')
                continue
        elif name:
            cands = by_name.get(name, [])
            if circle_name:
                cands = [s for s in cands if s.circle.name == circle_name]
            if len(cands) == 1:
                student = cands[0]
            elif len(cands) > 1:
                not_found.append(f'سطر {n}: «{name}» غير فريد — حدّد المعرّف')
                continue
        if student is None:
            not_found.append(f'سطر {n}: «{name or sid_raw}»')
            continue

        fields = []
        for field, max_length in PHONE_XLSX_FIELDS:
            raw = clean_cell(cell(row, cols[field]))
            if not raw:  # الفارغ لا يغيّر القيمة السابقة
                continue
            value = '' if raw == '-' else raw[:max_length]
            if value != getattr(student, field):
                setattr(student, field, value)
                fields.append(field)
        if fields:
            student.save(update_fields=fields + ['updated_at'])
            updated_ids.add(student.pk)
            report.append(f'{student.name}: {", ".join(fields)}')
        else:
            skipped += 1

    from .contact_excel import import_contacts_sheet
    def resolve_contact(sid, name, circle_name):
        if outside.get(sid) == name:
            return False
        student = by_id.get(sid)
        if not student or (name and student.name != name) or (circle_name and student.circle.name != circle_name):
            return None
        return student
    contact_changes = import_contacts_sheet(wb, resolve_contact, update_extras=True)
    if contact_changes:
        updated_ids.update(contact_changes)
        report.append(f'طلاب بتغييرات الأرقام الإضافية أو الأولوية: {len(contact_changes)}')
    wb.close()
    updated = len(updated_ids)
    return {'updated': updated, 'skipped': skipped, 'not_found': not_found,
            'lines': report[:50], 'changed_ids': list(updated_ids)}, updated


@login_required
def phones_export(request, fmt):
    """
    تصدير أرقام الطلاب:
      • vcf   — ملف جهات اتصال (يُستورد في الهاتف): اسم الطالب + كل أرقامه.
      • xlsx  — جدول لتعديل الأرقام ثم إعادة استيراده.
    النطاق: كل المسنَدين لحلقات حساب المستخدم، أو حلقة محددة عبر ?circle=.
    """
    students, circle = _phone_targets(request)
    students = list(students)
    allowed = {c['id'] for c in scoped_circles(request.user, cache_utils.circles())}
    students = [s for s in students if s.circle_id in allowed]
    tag = (circle.name if circle else 'كل_الحلقات').replace(' ', '_')

    if fmt == 'vcf':
        lines = []
        for s in students:
            phones = s.phones()
            if not phones:
                continue
            lines.append('BEGIN:VCARD')
            lines.append('VERSION:3.0')
            lines.append(f'N:{s.name};;;;')
            lines.append(f'FN:{s.name}' + (f' - {s.circle.name}' if s.circle_id else ''))
            for i, p in enumerate(phones):
                lines.append(f'TEL;TYPE=CELL{"".join(str(i + 1))}:{p}')
            if s.circle_id:
                lines.append(f'ORG:{s.circle.name}')
            lines.append('END:VCARD')
        body = '\r\n'.join(lines) + '\r\n'
        resp = HttpResponse(body, content_type='text/vcard; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="contacts_{tag}.vcf"'
        return resp

    if fmt == 'xlsx':
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        wb = Workbook()
        ws = wb.active
        ws.title = 'أرقام الطلاب'
        ws.sheet_view.rightToLeft = True
        ws.append(PHONE_XLSX_HEADERS)
        fill = PatternFill('solid', fgColor='EDE3D2')
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = fill
            c.alignment = Alignment(horizontal='center')
        for s in students:
            ws.append([s.id, s.name, s.circle.name if s.circle_id else 'بلا حلقة',
                       s.phone, s.phone_alt1, s.phone_alt2, s.notes,
                       s.phone_label, s.phone_alt1_label, s.phone_alt2_label])
        from .contact_excel import write_contacts_sheet
        write_contacts_sheet(wb, students)
        for col, width in zip('ABCDEFGHIJ', (10, 30, 24, 20, 18, 18, 26, 22, 22, 22)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = 'A2'
        buf = io.BytesIO()
        wb.save(buf)
        resp = HttpResponse(
            buf.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="phones_{tag}.xlsx"'
        return resp

    messages.error(request, 'صيغة غير مدعومة.')
    return redirect('phones_page')


@login_required
def phones_template(request):
    """نموذج Excel فارغ (بالترويسات فقط) لتعبئة الأرقام واستيرادها."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = 'أرقام الطلاب'
    ws.sheet_view.rightToLeft = True
    ws.append(PHONE_XLSX_HEADERS)
    from .contact_excel import write_contacts_sheet
    write_contacts_sheet(wb, [])
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill('solid', fgColor='EDE3D2')
        c.alignment = Alignment(horizontal='center')
    for col, width in zip('ABCDEFGHIJ', (22, 30, 24, 20, 18, 18, 26, 22, 22, 22)):
        ws.column_dimensions[col].width = width
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = 'attachment; filename="phones_template.xlsx"'
    return resp
