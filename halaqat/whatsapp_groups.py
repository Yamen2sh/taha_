"""قراءة عضوية مجموعات WAHA دون اعتبار تعذر تحديد المشارك عدم انضمام."""
import hashlib
import re
from contextlib import contextmanager
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import ValidationError

from .whatsapp_utils import wa_number

INVITE_CODE = re.compile(r'^[A-Za-z0-9]{20,24}$')
GROUP_ID = re.compile(r'^\d+(?:-\d+)?@g\.us$')


def validate_invite_link(value):
    if not value:
        return
    parts = urlsplit(value)
    if (parts.scheme != 'https' or parts.netloc != 'chat.whatsapp.com' or parts.query
            or parts.fragment or not INVITE_CODE.fullmatch(parts.path.strip('/'))
            or parts.path != '/' + parts.path.strip('/')):
        raise ValidationError('أدخل رابط دعوة واتساب أصليًا بصيغة https://chat.whatsapp.com/…')


class GroupLookupError(Exception):
    """فشل قراءة العضوية، ولا يُستنتج منه عدم الانضمام."""


def _extract_id(value):
    if isinstance(value, dict):
        value = value.get('_serialized') or value.get('id') or ''
        return value if isinstance(value, str) else ''
    return value if isinstance(value, str) else ''


def _http_reason(response):
    """يحوّل رمز خطأ WAHA إلى سبب مفهوم يدلّ على الإعداد الواجب تصحيحه."""
    code = getattr(response, 'status_code', 0)
    session = getattr(settings, 'WAHA_SESSION', 'taha') or 'taha'
    if code in (401, 403):
        return 'مفتاح WAHA_API_KEY غير صحيح أو غير مفعّل في خدمة WAHA.'
    if code == 404:
        return (f'لم تُوجد جلسة WAHA باسم «{session}» أو الرابط/المجموعة غير موجودة. '
                'تحقق من WAHA_SESSION (في النسخة المجانية يجب أن يكون default).')
    if code == 422:
        return f'جلسة «{session}» غير جاهزة: افتح لوحة WAHA وتأكد أنها WORKING وأن رمز QR ممسوح.'
    if code == 429 or code >= 500:
        return f'خدمة WAHA مشغولة أو متعثرة الآن (رمز {code})؛ أعد المحاولة بعد قليل.'
    return f'رفض WAHA الطلب (رمز {code}).'


class GroupsListUnavailable(GroupLookupError):
    """نقطة `/groups` غير مدعومة أو ردّها غير مفهوم؛ يُعاد إلى الفحص لكل مجموعة على حدة."""


_PHONE_SUFFIXES = ('@s.whatsapp.net', '@c.us')
_INVITE_ID_TTL = 7 * 24 * 3600          # رابط الدعوة ⇒ معرّف المجموعة لا يتغيّر عملياً


def _participant_number(participant):
    """
    رقم العضو الدولي أو '' إن لم يُعرف.

    صيغ WAHA: NOWEB الحديث `phoneNumber: …@s.whatsapp.net` مع `id: …@lid`،
    والأقدم `pn: …@c.us` أو `id: …@c.us`. المعرّف `@lid` وحده لا يكشف الرقم.
    """
    for key in ('phoneNumber', 'pn', 'id'):
        raw = _extract_id(participant.get(key))
        for suffix in _PHONE_SUFFIXES:
            if raw.endswith(suffix):
                number = wa_number(raw[:-len(suffix)].split(':')[0])      # يُسقط لاحقة الجهاز :12
                if number:
                    return number
    return ''


def _summarize(participants, size=None):
    """أرقام الأعضاء المعروفة + هل القائمة مكتملة (كل عضو معروف الرقم وبلا نقص عن العدد المعلن)."""
    numbers, unresolved, seen = set(), False, 0
    for participant in participants:
        if not isinstance(participant, dict):
            unresolved = True
            continue
        if participant.get('role') == 'left':
            continue
        seen += 1
        number = _participant_number(participant)
        if number:
            numbers.add(number)
        else:
            unresolved = True
    if isinstance(size, int) and not isinstance(size, bool) and size > seen:
        unresolved = True                                  # WAHA أعاد عدداً أقل من حجم المجموعة المعلن
    return {'numbers': sorted(numbers), 'complete': not unresolved}


def _settings():
    base = getattr(settings, 'WAHA_RENDER_URL', '').rstrip('/')
    key = getattr(settings, 'WAHA_API_KEY', '')
    if not base or not key:
        raise GroupLookupError('خدمة واتساب غير مهيأة.')
    return base, key, quote(getattr(settings, 'WAHA_SESSION', 'taha') or 'taha', safe='')


@contextmanager
def _waha_errors():
    """يترجم أعطال الشبكة والصيغة إلى GroupLookupError برسالة تدلّ على الإعداد الواجب تصحيحه."""
    try:
        yield
    except GroupLookupError:
        raise
    except requests.HTTPError as exc:
        raise GroupLookupError(_http_reason(exc.response)) from exc
    except requests.Timeout as exc:
        raise GroupLookupError('انتهت مهلة الاتصال بـ WAHA — قد تكون الخدمة نائمة (Render المجاني)؛ أعد المحاولة بعد دقيقة.') from exc
    except requests.ConnectionError as exc:
        raise GroupLookupError('تعذّر الوصول إلى WAHA — تحقق من WAHA_RENDER_URL وأن الخدمة تعمل.') from exc
    except (requests.RequestException, ValueError, TypeError) as exc:
        raise GroupLookupError('ردّ WAHA بصيغة غير متوقعة؛ تأكد من إصدار WAHA ومن الرابط.') from exc


def _group_id_from_invite(invite, base, key, session):
    info = requests.get(f'{base}/api/{session}/groups/join-info', params={'code': invite},
                        headers={'X-Api-Key': key}, timeout=30)
    info.raise_for_status()
    payload = info.json()
    group_id = _extract_id(payload.get('id')) if isinstance(payload, dict) else ''
    if not GROUP_ID.fullmatch(group_id):
        raise GroupLookupError('تعذّر تحديد المجموعة من رابط الدعوة.')
    return group_id


def fetch_group(invite):
    """
    فحص مجموعة واحدة (طريقة احتياطية): join-info ثم participants/v2.
    الأسلوب المعتمد للفحص الجماعي هو `fetch_groups` (طلب `/groups` واحد).

    عند وجود @lid بلا رقم مطابق لا نستطيع إثبات غياب أي رقم؛ تظهر النتيجة مجهولة.
    لا ينضم الحساب للمجموعة تلقائيًا ولا يُنشئ/يغيّر روابط الدعوة.
    """
    try:
        validate_invite_link(invite)
    except ValidationError as exc:
        raise GroupLookupError('رابط الدعوة غير صالح.') from exc
    if not invite:
        raise GroupLookupError('لم يُضبط رابط المجموعة.')
    base, key, session = _settings()
    with _waha_errors():
        group_id = _group_id_from_invite(invite, base, key, session)
        result = requests.get(f'{base}/api/{session}/groups/{quote(group_id, safe="")}/participants/v2',
                              headers={'X-Api-Key': key}, timeout=30)
        result.raise_for_status()
        participants = result.json()
        if not isinstance(participants, list) or not participants:
            raise GroupLookupError('بيانات أعضاء المجموعة فارغة أو غير مكتملة.')
        return _summarize(participants)


def fetch_all_groups():
    """
    طلب واحد `GET /api/{session}/groups` يعيد كل مجموعات الحساب بأعضائها:
    {معرّف المجموعة: {'numbers', 'complete', 'subject'}}. لا يحوي رابط الدعوة، فيُطابَق بالمعرّف.
    """
    base, key, session = _settings()
    with _waha_errors():
        response = requests.get(f'{base}/api/{session}/groups', headers={'X-Api-Key': key}, timeout=90)
        if getattr(response, 'status_code', 200) in (404, 405):
            raise GroupsListUnavailable(_http_reason(response))
        response.raise_for_status()
        payload = response.json()
        items = list(payload.values()) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise GroupsListUnavailable('ردّ WAHA على قائمة المجموعات بصيغة غير متوقعة.')
        groups = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            group_id = _extract_id(item.get('id'))
            participants = item.get('participants')
            if GROUP_ID.fullmatch(group_id) and isinstance(participants, list) and participants:
                summary = _summarize(participants, item.get('size'))
                summary['subject'] = str(item.get('subject') or '')
                groups[group_id] = summary
        if not groups:
            raise GroupsListUnavailable('لم تُرجع WAHA أي مجموعة بأعضائها.')
        return groups


def resolve_group_id(invite, refresh=False):
    """معرّف المجموعة من رابط الدعوة (join-info) مع حفظه أسبوعاً؛ `refresh` يتجاوز المحفوظ."""
    try:
        validate_invite_link(invite)
    except ValidationError as exc:
        raise GroupLookupError('رابط الدعوة غير صالح.') from exc
    if not invite:
        raise GroupLookupError('لم يُضبط رابط المجموعة.')
    cache_key = 'wa-invite-id:' + hashlib.sha256(invite.encode('utf-8')).hexdigest()
    if not refresh:
        cached = caches['memory'].get(cache_key)
        if cached:
            return cached
    base, key, session = _settings()
    with _waha_errors():
        group_id = _group_id_from_invite(invite, base, key, session)
    caches['memory'].set(cache_key, group_id, _INVITE_ID_TTL)
    return group_id


def _from_snapshot(invite, snapshot):
    group_id = resolve_group_id(invite)
    if group_id not in snapshot:
        group_id = resolve_group_id(invite, refresh=True)           # قد يكون المعرّف المحفوظ قديماً
    data = snapshot.get(group_id)
    if data is None:
        raise GroupLookupError('حساب واتساب المربوط بـ WAHA ليس عضواً في هذه المجموعة، '
                               'فلا يمكن قراءة أعضائها — أضف رقم الحساب إليها أولاً.')
    return {'numbers': data['numbers'], 'complete': data['complete']}


def fetch_groups(invites):
    """
    فحص عدة مجموعات بطلب `/groups` واحد (+ join-info مخزَّن لكل رابط).
    يعيد {الرابط: {'numbers','complete'} أو GroupLookupError}؛ وإن تعذّرت نقطة `/groups`
    (إصدار قديم) يُفحص كل رابط بالطريقة الاحتياطية. عطل الشبكة/المفتاح يُنسب لكل الروابط دون تكرار الطلب.
    """
    invites = [i for i in dict.fromkeys(invites) if i]
    try:
        snapshot = fetch_all_groups()
    except GroupsListUnavailable:
        snapshot = None
    except GroupLookupError as exc:
        return {invite: exc for invite in invites}
    results = {}
    for invite in invites:
        try:
            results[invite] = fetch_group(invite) if snapshot is None else _from_snapshot(invite, snapshot)
        except GroupLookupError as exc:
            results[invite] = exc
    return results


def membership(entries, group):
    """joined / missing / unknown / no_phone؛ الانضمام لأي رقم يكفي."""
    numbers = {entry.get('wa') for entry in entries if entry.get('wa')}
    if not numbers:
        return 'no_phone'
    if not group:
        return 'unknown'
    if numbers.intersection(group['numbers']):
        return 'joined'
    return 'missing' if group.get('complete') else 'unknown'
