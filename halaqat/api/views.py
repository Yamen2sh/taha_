"""
واجهة REST للأستاذ — صنفان فقط كما طُلب:

  • CircleAPIView  → «صفحة الحلقة»:  حلقاتي، بطاقة الحلقة، طلابها، حالات اليوم،
                     حفظ الحضور، آخر التسميعات والسبر.
  • StatsAPIView   → «صفحة الإحصاءات الخاصة به»: الفترة، النطاق، ملخص، شهري،
                     حسب الحلقة/الدورة، رسم يومي، وجدول الطلاب (بفرز وبحث وتقسيم).

كلاهما مبنيّ على DRF APIView (صنف) ويرث نفس منطق الموقع، فلا تختلف الأرقام.
"""
import datetime

from django.utils import timezone
from rest_framework import status
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from .. import cache_utils, views
from ..models import Attendance, Circle, Recitation, Sabr, TeacherAttendance
from ..quran import page_of
from . import serializers
from .permissions import IsTeacherOrAdmin, allowed_circle_ids, can_access_circle
from .stats_service import build_params, build_stats, resolve_scope

WEEK_LABELS = ('هذا الأسبوع', 'الأسبوع الماضي', 'قبل أسبوعين', 'قبل 3 أسابيع')


class _Scoped(APIView):
    """أساس مشترك: يمنع المشاهد ويحسب حلقات المستخدم مرة واحدة."""

    permission_classes = [IsTeacherOrAdmin]

    def allowed(self):
        return allowed_circle_ids(self.request.user)

    def scoped_circles(self):
        """حلقات المستخدم ككائنات (كل الحلقات للمدير)."""
        allowed = self.allowed()
        qs = Circle.objects.select_related('teacher').order_by('display_order', 'name', 'id')
        return qs if allowed is None else qs.filter(id__in=allowed)

    def deny(self, msg='لا تملك صلاحية على هذه الحلقة'):
        return Response({'detail': msg}, status=status.HTTP_403_FORBIDDEN)


# ══════════════════════════════════════════════════════════════
#  صفحة الحلقة
# ══════════════════════════════════════════════════════════════

class CircleAPIView(_Scoped):
    """
    GET  /api/v1/teacher/circles/                     → حلقاتي
    GET  /api/v1/teacher/circles/<id>/                → بطاقة الحلقة + طلابها + حالات اليوم
    POST /api/v1/teacher/circles/<id>/attendance/     → حفظ الحضور (فرد/مجموعة)

    كل نتيجة محصورة في حلقات المستخدم؛ طلب حلقة ليست له = 403.
    """

    def get(self, request, circle_id=None):
        if circle_id is None:
            return self._list(request)
        return self._detail(request, circle_id)

    def post(self, request, circle_id=None):
        if circle_id is None:
            return Response({'detail': 'حدّد الحلقة في المسار.'},
                            status=status.HTTP_405_METHOD_NOT_ALLOWED)
        return self._save_attendance(request, circle_id)

    # ── حلقاتي ──
    def _list(self, request):
        circles = list(self.scoped_circles())
        today = timezone.localdate()
        ids = [c.id for c in circles]

        today_by_circle = {cid: {'recorded': 0, 'present': 0, 'absent': 0, 'late': 0,
                                 'excused': 0, 'complete': False, 'total': 0}
                           for cid in ids}
        for row in (Attendance.objects
                    .filter(date=today, student__circle_id__in=ids)
                    .values('student__circle_id', 'status')
                    .order_by()):
            slot = today_by_circle[row['student__circle_id']]
            slot['recorded'] += 1
            slot[row['status']] = slot.get(row['status'], 0) + 1

        teacher_done = set(TeacherAttendance.objects.filter(date=today)
                           .values_list('circle_id', flat=True))
        for c in circles:
            slot = today_by_circle[c.id]
            slot['total'] = c.current_student_count() + (1 if c.teacher_id else 0)
            slot['teacher_recorded'] = bool(c.teacher_id and c.id in teacher_done)
            recorded = slot['recorded'] + (1 if slot['teacher_recorded'] else 0)
            slot['recorded_total'] = recorded
            slot['complete'] = slot['total'] > 0 and recorded >= slot['total']

        ser = serializers.CircleBriefSerializer(
            circles, many=True, context={'today_by_circle': today_by_circle})
        return Response({
            'today': today.isoformat(),
            'count': len(circles),
            'circles': ser.data,
        })

    # ── بطاقة الحلقة + الطلاب ──
    def _detail(self, request, circle_id):
        if not can_access_circle(request.user, circle_id):
            return self.deny()
        circle = get_object_or_404(
            Circle.objects.select_related('teacher', 'substitute_teacher'), pk=circle_id)

        selected_date = _parse_date(request.query_params.get('date')) or timezone.localdate()
        if selected_date > timezone.localdate():
            selected_date = timezone.localdate()

        students = list(circle.current_students().order_by('name'))
        ids = [s.id for s in students]

        existing = dict(Attendance.objects
                        .filter(student_id__in=ids, date=selected_date)
                        .values_list('student_id', 'status'))
        history = views._attendance_history(
            Attendance, {'student__circle': circle}, ids, selected_date)

        # آخر صفحة مسمّعة + آخر تسميع/سبر لكل طالب
        last_rec = {}
        for r in (Recitation.objects.filter(student_id__in=ids).exclude(partner_role='listener')
                  .order_by('student_id', '-date', '-id')
                  .values('student_id', 'date', 'to_page', 'to_surah', 'to_ayah')):
            sid = r['student_id']
            if sid in last_rec:
                continue
            page = r['to_page']
            if not page:
                try:
                    page = page_of(r['to_surah'], r['to_ayah'])
                except Exception:
                    page = None
            last_rec[sid] = {'date': r['date'], 'page': page}

        last_sabr = {}
        for r in (Sabr.objects.filter(student_id__in=ids)
                  .order_by('student_id', '-date').values('student_id', 'date')):
            last_sabr.setdefault(r['student_id'], r['date'])

        rate_30 = {s.id: s.attendance_rate(30) for s in students}

        rows = []
        for s in students:
            st = existing.get(s.id, '')
            rec = last_rec.get(s.id) or {}
            rows.append({
                'student': s,
                'status': st,
                'status_display': dict(Attendance.STATUS_CHOICES).get(st, 'لم يُسجَّل'),
                'history': _history_blocks(history.get(s.id)),
                'rate_30': rate_30.get(s.id),
                'last_page': rec.get('page'),
                'last_recitation_on': rec.get('date'),
                'last_sabr_on': last_sabr.get(s.id),
            })

        data = serializers.CircleStudentRowSerializer(rows, many=True).data
        counts = {k: sum(1 for v in existing.values() if v == k)
                  for k in ('present', 'late', 'absent', 'excused')}
        counts['unrecorded'] = max(len(students) - len(existing), 0)

        return Response({
            'circle': {
                'id': circle.id,
                'name': circle.name,
                'description': circle.description,
                'teacher': serializers.TeacherBriefSerializer(circle.teacher).data
                if circle.teacher else None,
                'is_substituted': circle.is_substituted_on(selected_date),
                'students_count': circle.current_student_count(),
            },
            'date': selected_date.isoformat(),
            'today': timezone.localdate().isoformat(),
            'counts': counts,
            'students': data,
        })

    # ── حفظ الحضور ──
    def _save_attendance(self, request, circle_id):
        if not can_access_circle(request.user, circle_id):
            return self.deny()
        circle = get_object_or_404(Circle, pk=circle_id)

        ser = serializers.AttendanceWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        day = data['date']
        if day > timezone.localdate():
            return Response({'detail': 'لا يمكن تسجيل حضور لتاريخ مستقبلي.'},
                            status=status.HTTP_400_BAD_REQUEST)

        ids = [data['student_id']] if data.get('student_id') else list(data['student_ids'])
        # المفصول والموقوف خارج الحلقة: الحفظ يقتصر على الموجودين فعلاً
        valid = set(circle.current_students().filter(id__in=ids).values_list('id', flat=True))
        rejected = [i for i in ids if i not in valid]
        if not valid:
            return Response({'detail': 'لا يوجد طالب مسنَد لهذه الحلقة في القائمة.',
                             'rejected': rejected}, status=status.HTTP_400_BAD_REQUEST)

        saved = []
        for sid in valid:
            Attendance.objects.update_or_create(
                student_id=sid, date=day, defaults={'status': data['status']})
            saved.append(sid)

        counts = {k: Attendance.objects.filter(student__circle=circle, date=day, status=k).count()
                  for k in ('present', 'late', 'absent', 'excused')}
        return Response({
            'ok': True,
            'date': day.isoformat(),
            'status': data['status'],
            'saved': saved,
            'rejected': rejected,
            'counts': counts,
        }, status=status.HTTP_200_OK)


def _history_blocks(hist):
    """يحوّل شكل التاريخ إلى قائمة صريحة للعميل (بلا بنية متداخلة غامضة)."""
    if not hist:
        return None
    out = []
    for i, week in enumerate(hist.get('weeks') or []):
        out.append({
            'label': (WEEK_LABELS[back] if (back := len(hist['weeks']) - 1 - i) < len(WEEK_LABELS)
                      else f'أسبوع {i + 1}'),
            'start': week.get('start').isoformat() if week.get('start') else None,
            'cells': [{'date': c.get('date').isoformat() if c.get('date') else None,
                       'status': c.get('status')} for c in (week.get('cells') or [])],
        })
    return {'weeks': out, 'rate': hist.get('rate')}


def _parse_date(value):
    if not value:
        return None
    for fmt in ('%Y-%m-%d',):
        try:
            return datetime.datetime.strptime(value, fmt).date()
        except (TypeError, ValueError):
            continue
    return None


# ══════════════════════════════════════════════════════════════
#  الإحصاءات الخاصة بالأستاذ
# ══════════════════════════════════════════════════════════════

class StatsAPIView(_Scoped):
    """
    GET /api/v1/teacher/stats/            → إحصاءات حلقات الأستاذ
    GET /api/v1/teacher/stats/meta/       → القيم المتاحة (افتراضي الفترة، خيارات الفرز)

    معاملات الاستعلام: circle · from · to · sort · dir · age_min · age_max · q · page
    """

    def get(self, request, part=None):
        if part == 'meta':
            return self._meta(request)
        if part not in (None, ''):
            return Response({'detail': 'مسار غير معروف.'}, status=status.HTTP_404_NOT_FOUND)
        return self._stats(request)

    def _meta(self, request):
        today = timezone.localdate()
        circles = [{'id': c.id, 'name': c.name} for c in self.scoped_circles()]
        allowed = self.allowed()
        first = views._first_record_date(sorted(allowed) if allowed is not None else None) or today
        return Response({
            'today': today.isoformat(),
            'first_record': first.isoformat(),
            'circles': circles,
            'default_scope': circles[0]['id'] if len(circles) == 1 else 'all',
            'sorts': [
                {'key': 'absence', 'label': 'الأعلى نسبة غياب'},
                {'key': 'rate', 'label': 'الأعلى نسبة حضور'},
                {'key': 'present', 'label': 'الأعلى حضوراً'},
                {'key': 'late', 'label': 'الأكثر تأخراً'},
                {'key': 'excused', 'label': 'الأكثر إذناً'},
                {'key': 'unrecorded', 'label': 'الأكثر أياماً غير مسجّلة'},
                {'key': 'name', 'label': 'أبجدياً'},
                {'key': 'age', 'label': 'حسب العمر'},
                {'key': 'circle', 'label': 'حسب الحلقة'},
                {'key': 'sabr', 'label': 'الأكثر سبراً'},
            ],
            'quick_ranges': [
                {'label': 'هذا الشهر', 'from': today.replace(day=1).isoformat(), 'to': today.isoformat()},
                {'label': 'آخر 30 يوماً',
                 'from': (today - datetime.timedelta(days=29)).isoformat(), 'to': today.isoformat()},
                {'label': 'آخر 3 أشهر',
                 'from': (today - datetime.timedelta(days=89)).isoformat(), 'to': today.isoformat()},
                {'label': 'كل الفترة', 'from': first.isoformat(), 'to': today.isoformat()},
            ],
        })

    def _stats(self, request):
        p = request.query_params
        allowed = self.allowed()
        try:
            scope, circle = resolve_scope(request.user, p.get('circle'), allowed)
        except ValueError as exc:
            body = {'detail': str(exc)}
            code = (status.HTTP_403_FORBIDDEN if 'صلاحية' in str(exc)
                    else status.HTTP_400_BAD_REQUEST)
            return Response(body, status=code)

        date_from, date_to = _parse_date(p.get('from')), _parse_date(p.get('to'))
        if p.get('from') and not date_from:
            return Response({'detail': 'صيغة «from» غير صحيحة (YYYY-MM-DD).'},
                            status=status.HTTP_400_BAD_REQUEST)
        if p.get('to') and not date_to:
            return Response({'detail': 'صيغة «to» غير صحيحة (YYYY-MM-DD).'},
                            status=status.HTTP_400_BAD_REQUEST)
        if date_from and date_to and date_from > date_to:
            return Response({'detail': 'تاريخ البداية بعد تاريخ النهاية.'},
                            status=status.HTTP_400_BAD_REQUEST)

        def _int(name):
            raw = p.get(name)
            if raw in (None, ''):
                return None
            try:
                return int(raw)
            except (TypeError, ValueError):
                return None

        page = _int('page') or 1
        params = build_params(
            circle_id=(scope if scope != 'all' else None),
            date_from=date_from, date_to=date_to,
            sort=p.get('sort'), sort_dir=p.get('dir'),
            age_min=_int('age_min'), age_max=_int('age_max'),
            q=p.get('q'), who='students', page=page,
        )
        data = build_stats(request.user, params, page_size=25)
        data['scope']['circle_id'] = circle.id if circle else None
        data['scope']['circle_name'] = circle.name if circle else None
        return Response(data)
