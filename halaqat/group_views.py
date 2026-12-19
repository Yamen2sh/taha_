"""إعدادات عضوية مجموعات واتساب؛ لا تنفّذ القراءة أي إرسال."""
import hashlib
from urllib.parse import urlencode

from django.contrib import messages
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .models import Circle, WhatsAppGroupSettings
from .roles import admin_account_required
from .whatsapp_groups import GroupLookupError, fetch_groups, membership, validate_invite_link


def _key(invite):
    return 'wa-group:' + hashlib.sha256(invite.encode('utf-8')).hexdigest()


def cached(invite):
    return caches['memory'].get(_key(invite)) if invite else None


def _general():
    return WhatsAppGroupSettings.objects.filter(pk=1).first()


def group_rows(students):
    config = _general()
    general = cached(config.general_invite) if config else None
    group_cache = {}
    rows = []
    for student in students:
        invite = student.circle.whatsapp_group_invite
        if invite not in group_cache:
            group_cache[invite] = cached(invite)
        entries = student.phone_entries()
        rows.append({'student': student, 'general': membership(entries, general),
                     'circle_status': membership(entries, group_cache[invite])})
    return rows


@admin_account_required
def group_settings(request):
    config = _general()
    if request.method == 'POST':
        invite = request.POST.get('general_invite', '').strip()
        try:
            validate_invite_link(invite)
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages))
        else:
            WhatsAppGroupSettings.objects.update_or_create(pk=1, defaults={'general_invite': invite})
            messages.success(request, 'حُفظ رابط المجموعة العامة.')
            return redirect('whatsapp_group_settings')
    return render(request, 'halaqat/whatsapp_group_settings.html', {
        'general_invite': config.general_invite if config else '',
        'circles': Circle.objects.order_by('display_order', 'name'), 'active_nav': 'phones',
    })


@admin_account_required
@require_POST
def group_refresh(request):
    circle_raw = request.POST.get('circle', '').strip()
    if circle_raw and (not circle_raw.isascii() or not circle_raw.isdecimal()
                       or len(circle_raw) > 18
                       or not Circle.objects.filter(pk=int(circle_raw)).exists()):
        messages.error(request, 'الحلقة غير صالحة.')
        return redirect('phones_page')
    circle_id = int(circle_raw) if circle_raw else None
    config = _general()
    general = config.general_invite if config else ''
    circles = Circle.objects.filter(pk=circle_id) if circle_id else Circle.objects.all()
    invites = set(circles.exclude(whatsapp_group_invite='').values_list('whatsapp_group_invite', flat=True))
    if general:
        invites.add(general)
    if not invites:
        messages.warning(request, 'لم يُضبط أي رابط مجموعة؛ أضف الروابط أولًا.')
    errors = incomplete = 0
    for invite in invites:
        caches['memory'].delete(_key(invite))
    # طلب `/groups` واحد لكل الروابط بدل طلب لكل مجموعة
    for invite, outcome in (fetch_groups(sorted(invites)) if invites else {}).items():
        if isinstance(outcome, GroupLookupError):
            errors += 1
        else:
            caches['memory'].set(_key(invite), outcome, 300)
            incomplete += not outcome.get('complete', False)
    if errors:
        messages.warning(request, f'تعذّر فحص {errors} مجموعة؛ تظهر حالتها غير معروفة.')
    elif incomplete:
        messages.warning(request, f'تعذّر تحديد أرقام بعض أعضاء {incomplete} مجموعة؛ النتائج غير المؤكدة تظهر مجهولة.')
    elif invites:
        messages.success(request, 'اكتمل فحص المجموعات؛ النتائج مؤقتة لخمس دقائق.')
    return redirect(reverse('phones_page') + ('?' + urlencode({'circle': circle_id}) if circle_id else ''))
