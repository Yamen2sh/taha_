"""قراءة عضوية مجموعات WAHA دون اعتبار تعذر تحديد المشارك عدم انضمام."""
import re
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings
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


def fetch_group(invite):
    """يرجع الأرقام المعرّفة وما إذا كانت القائمة كاملة وقابلة للمطابقة.

    عند وجود @lid بلا رقم مطابق لا نستطيع إثبات غياب أي رقم؛ تظهر النتيجة مجهولة.
    لا ينضم الحساب للمجموعة تلقائيًا ولا يُنشئ/يغيّر روابط الدعوة.
    """
    try:
        validate_invite_link(invite)
    except ValidationError as exc:
        raise GroupLookupError('رابط الدعوة غير صالح.') from exc
    if not invite:
        raise GroupLookupError('لم يُضبط رابط المجموعة.')
    base = getattr(settings, 'WAHA_RENDER_URL', '').rstrip('/')
    key = getattr(settings, 'WAHA_API_KEY', '')
    if not base or not key:
        raise GroupLookupError('خدمة واتساب غير مهيأة.')
    session = quote(getattr(settings, 'WAHA_SESSION', 'taha') or 'taha', safe='')
    url = f'{base}/api/{session}/groups/'
    try:
        info = requests.get(url + 'join-info', params={'code': invite},
                            headers={'X-Api-Key': key}, timeout=30)
        info.raise_for_status()
        payload = info.json()
        group_id = _extract_id(payload.get('id')) if isinstance(payload, dict) else ''
        if not GROUP_ID.fullmatch(group_id):
            raise GroupLookupError('تعذّر تحديد المجموعة من رابط الدعوة.')
        result = requests.get(url + quote(group_id, safe='') + '/participants/v2',
                              headers={'X-Api-Key': key}, timeout=30)
        result.raise_for_status()
        participants = result.json()
        if not isinstance(participants, list) or not participants:
            raise GroupLookupError('بيانات أعضاء المجموعة فارغة أو غير مكتملة.')
        numbers, unresolved = set(), False
        for participant in participants:
            if not isinstance(participant, dict):
                unresolved = True
                continue
            if participant.get('role') == 'left':
                continue
            pn = _extract_id(participant.get('pn')) or _extract_id(participant.get('id'))
            if pn.endswith('@c.us'):
                number = wa_number(pn[:-5])
                if number:
                    numbers.add(number)
                    continue
            unresolved = True
        return {'numbers': sorted(numbers), 'complete': not unresolved}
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
