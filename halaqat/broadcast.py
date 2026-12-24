"""رسالة واتساب لمجموعة مختارة من الطلاب: معاينة المستلمين ثم تأكيد ثم إرسال."""
import datetime
import logging
import secrets
import threading
import time
from random import randint

from django.contrib import messages
from django.core import signing
from django.core.cache import cache
from django.db import connections
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Circle, Course, Student
from .roles import admin_account_required
from .telegram_utils import send_telegram_message
from .views import _WHATSAPP_SEND_LOCK
from .whatsapp_utils import (normalize_chat_id, send_whatsapp_text, wake_whatsapp_service,
                             whatsapp_number_available)

SALT = 'whatsapp-group-preview'
# توحيد أشكال الهمزة حتى لا تتفرق أسماء «أ/إ/آ/ا»، وحذف التشكيل
_SORT_MAP = str.maketrans('أإآٱ', 'اااا', 'ًٌٍَُِّْـ')


def _back():
    return redirect(reverse('admin_panel') + '#whatsapp')


def _render_text(template, name, circle_name):
    return template.format(student_name=name, circle_name=circle_name,
                           date=timezone.localdate().isoformat())


def _group(post):
    """يعيد (اسم المجموعة، طلابها). المفصولون لا يُراسَلون أبداً."""
    base = Student.objects.filter(withdrawn_at__isnull=True)
    enrolled = base.filter(circle__isnull=False, parked_at__isnull=True, waiting_since__isnull=True)
    kind = post.get('group')
    if kind == 'all':
        return 'كل طلاب الحلقات', enrolled
    if kind == 'circles':
        ids = [int(i) for i in post.getlist('circles')]
        names = list(Circle.objects.filter(pk__in=ids).values_list('name', flat=True))
        if not names:
            raise ValueError('اختر حلقة واحدة على الأقل.')
        return '، '.join(names), enrolled.filter(circle_id__in=ids)
    if kind == 'course':
        course = Course.objects.filter(pk=int(post.get('course') or 0)).first()
        if not course:
            raise ValueError('اختر الدورة أو الدرس.')
        return course.name, base.filter(courses=course)
    if kind == 'waiting':
        return 'قائمة الانتظار', base.filter(waiting_since__isnull=False)
    raise ValueError('اختر المجموعة المراد مراسلتها.')


@admin_account_required
@require_POST
def preview(request):
    text = (request.POST.get('message') or '').strip()
    try:
        if not text:
            raise ValueError('اكتب نص الرسالة.')
        try:
            _render_text(text, 'x', 'x')
        except (KeyError, IndexError, ValueError, AttributeError):
            raise ValueError('أقواس غير صحيحة. المسموح فقط: {student_name} و {circle_name} و {date}')
        title, students = _group(request.POST)
    except (ValueError, OverflowError) as error:
        messages.error(request, str(error))
        return _back()

    people = []
    for s in (students.select_related('circle').prefetch_related('extra_phones')
              .order_by('circle__name', 'name', 'pk')):
        phones = s.phones()
        people.append({'id': s.pk, 'name': s.name, 'circle': s.circle.name if s.circle_id else '',
                       'phones': phones, 'can_send': any(normalize_chat_id(p) for p in phones)})
    if request.POST.get('group') == 'all':
        people.sort(key=lambda p: ' '.join(p['name'].translate(_SORT_MAP).split()))
    token = signing.dumps({'user': request.user.pk, 'title': title, 'message': text,
                           'people': people, 'nonce': secrets.token_hex(24)},
                          salt=SALT, compress=True)
    return render(request, 'halaqat/whatsapp_group_preview.html', {
        'people': people, 'title': title, 'message_text': text, 'token': token,
        'sendable': sum(p['can_send'] for p in people), 'active_nav': 'admin',
    })


@admin_account_required
@require_POST
def confirm(request):
    try:
        data = signing.loads(request.POST.get('preview_token', ''), salt=SALT, max_age=1800)
        if data['user'] != request.user.pk:
            raise ValueError
        candidates = {p['id']: p for p in data['people'] if p['can_send']}
        selected = {int(i) for i in request.POST.getlist('recipients')}
        if not selected or not selected.issubset(candidates):
            raise ValueError
    except (signing.BadSignature, ValueError, TypeError, KeyError):
        messages.error(request, 'لم تُحدَّد أسماء أو انتهت المعاينة؛ أعد المعاينة.')
        return _back()

    if not _WHATSAPP_SEND_LOCK.acquire(blocking=False):
        messages.warning(request, 'هناك عملية إرسال جارية؛ انتظر حتى تنتهي.')
        return _back()
    started = False
    try:
        if not cache.add('wa-group-used:' + data['nonce'], 'used', timeout=1800):
            messages.warning(request, 'سبق تأكيد هذه المعاينة.')
            return _back()
        chosen = [p for p in data['people'] if p['id'] in selected]
        threading.Thread(target=_run, args=(data['title'], data['message'], chosen),
                         daemon=True).start()
        started = True
    finally:
        if not started:
            _WHATSAPP_SEND_LOCK.release()
    messages.success(request, f'بدأ تجهيز الإرسال إلى {len(chosen)} طالباً. يبدأ خلال دقيقة تقريباً.')
    return _back()


def _send(title, template, people):
    current = {s.pk: s for s in Student.objects.filter(
        pk__in=[p['id'] for p in people], withdrawn_at__isnull=True,
    ).prefetch_related('extra_phones')}
    sent, failed, changed = [], [], []
    for index, person in enumerate(people):
        student = current.get(person['id'])
        # لا نرسل إلى رقم لم يره المستخدم في المعاينة
        if student is None or student.phones() != person['phones']:
            changed.append(person['name'])
            continue
        text = _render_text(template, person['name'], person['circle'])
        for phone in person['phones']:
            chat_id = normalize_chat_id(phone)
            if not chat_id or whatsapp_number_available(chat_id) is False:
                continue
            if send_whatsapp_text(chat_id, text):
                sent.append(person['name'])
                if index != len(people) - 1:
                    time.sleep(randint(1, 10))
                break
        else:
            failed.append(person['name'])

    lines = [f'📤 تقرير رسالة واتساب: {title} ({datetime.date.today().isoformat()})',
             f'✅ نجح ({len(sent)}): {"، ".join(sent) or "لا يوجد"}',
             f'❌ فشل ({len(failed)}): {"، ".join(failed) or "لا يوجد"}']
    if changed:
        lines.append(f'⏭ تغيرت بياناتهم بعد المعاينة: {"، ".join(changed)}')
    send_telegram_message('\n'.join(lines))


def _run(title, template, people):
    try:
        start = time.monotonic()
        if wake_whatsapp_service():
            time.sleep(max(0, 60 - (time.monotonic() - start)))
        _send(title, template, people)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception('فشل إرسال رسالة المجموعة عبر واتساب')
        send_telegram_message('❌ تعذّر إكمال إرسال رسالة المجموعة عبر واتساب.')
    finally:
        _WHATSAPP_SEND_LOCK.release()
        connections.close_all()
