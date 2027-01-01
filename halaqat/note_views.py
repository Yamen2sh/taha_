"""نماذج الصفحة الرئيسية لملاحظات الطلاب، بجلسة Django وCSRF."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from . import permissions, student_notes


def _allowed(request):
    return permissions.has_cap(request.user, 'student_notes.write')


@login_required
@require_POST
def add(request):
    if not _allowed(request):
        return HttpResponseForbidden()
    raw = request.POST.get('student_id', '')
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 18:
        messages.error(request, 'اختر طالبًا صالحًا.')
        return redirect('home')
    student = get_object_or_404(student_notes.accessible_students(request.user), pk=int(raw))
    try:
        student_notes.create_note(request.user, student, request.POST.get('text'))
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    else:
        messages.success(request, 'أُضيفت الملاحظة.')
    return redirect('home')


@login_required
@require_POST
def update(request, note_id):
    if not _allowed(request):
        return HttpResponseForbidden()
    note = get_object_or_404(student_notes.visible_notes(request.user), pk=note_id)
    if not student_notes.can_edit(request.user, note):
        return HttpResponseForbidden()
    try:
        student_notes.update_note(request.user, note, request.POST.get('text'))
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    else:
        messages.success(request, 'حُفظ تعديل الملاحظة.')
    return redirect('home')


@login_required
@require_POST
def delete(request, note_id):
    if not _allowed(request):
        return HttpResponseForbidden()
    note = get_object_or_404(student_notes.visible_notes(request.user), pk=note_id)
    if not student_notes.can_edit(request.user, note):
        return HttpResponseForbidden()
    note.delete()
    messages.success(request, 'حُذفت الملاحظة.')
    return redirect('home')
