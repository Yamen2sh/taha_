"""نوافذ الطالب داخل الصفحة: أرقامه (إضافة/حذف) وتقريره اليومي."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from . import cache_utils, contact_ops, daily_report
from .models import PHONE_RELATIONS, Student
from .roles import can_use_student


def _student(request, student_id):
    student = get_object_or_404(Student.objects.select_related('circle'), pk=student_id)
    if not can_use_student(request.user, student):
        return None, JsonResponse({'ok': False, 'error': 'هذا الطالب ليس في حلقاتك.'}, status=403)
    return student, None


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def phones(request, student_id):
    """GET: الأرقام. POST step=preview ⇒ وصف ورمز؛ step=confirm ⇒ حفظ (نفس قواعد صفحة الأرقام)."""
    student, error = _student(request, student_id)
    if error:
        return error
    extra = {}
    if request.method == 'POST':
        try:
            if request.POST.get('step') == 'confirm':
                student, detail = contact_ops.apply_confirmed(
                    request.POST.get('token'), request.user.pk, student.pk,
                    may_edit=lambda s: can_use_student(request.user, s))
                contact_ops.notify(student, detail, request.user.get_username())
                cache_utils.invalidate_reference()
                student = Student.objects.get(pk=student.pk)
                extra = {'description': detail}
            else:
                token, description, _ = contact_ops.build_preview(student, request.user.pk, request.POST)
                extra = {'token': token, 'description': description}
        except contact_ops.ContactConflict as exc:
            return JsonResponse({'ok': False, 'error': str(exc)}, status=409)
        except ValueError as exc:
            return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
    return JsonResponse({'ok': True, 'student': {'id': student.id, 'name': student.name},
                         'phones': student.phone_entries(), 'relations': list(PHONE_RELATIONS), **extra})


@login_required
@never_cache
@require_GET
def daily_report_image(request, student_id):
    student, error = _student(request, student_id)
    if error:
        return error
    day = daily_report.parse_day(request.GET.get('date'))
    if day is None:
        return JsonResponse({'ok': False, 'error': 'صيغة التاريخ غير صحيحة (YYYY-MM-DD).'}, status=400)
    return HttpResponse(daily_report.render_png(daily_report.data(student, day)), content_type='image/png')
