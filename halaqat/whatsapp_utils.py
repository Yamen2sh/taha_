import unicodedata
import logging
import requests
from django.conf import settings

logger = logging.getLogger('halaqat.whatsapp')
REQUEST_TIMEOUT = 30


def _is_configured():
    return bool(getattr(settings, 'WAHA_RENDER_URL', '') and getattr(settings, 'WAHA_API_KEY', ''))


COUNTRY_CODE = '963'          # سوريا — الأرقام تُدخَل غالباً محلية (09xxxxxxxx)


def wa_number(phone):
    """
    الرقم بصيغة دولية بلا رموز، جاهزاً لـ wa.me — بصيغة واحدة لكل النظام.

    يقبل كل ما يُكتب عملياً:
      0942123456 · 942123456 · 963942123456 · +963942123456
      · 00963942123456 · 00963 942 123 456
    ويُرجع '' حين لا يمكن استنتاج رقم سوري صالح.

    المصدر الوحيد لهذه القاعدة: يستخدمه إرسال واتساب في الموقع، وعرض الأرقام
    في واجهة التطبيق، ورابط المراسلة في التطبيق — فلا يختلف رقم بين مكانين.
    """
    if not phone:
        return ''
    digits = ''.join(str(unicodedata.decimal(ch)) for ch in str(phone) if ch.isdecimal())
    if not digits:
        return ''
    # 00963… أو 00…
    if digits.startswith('00'):
        digits = digits[2:]
    # بادئة محلية: 0942… → 942…
    if digits.startswith('0'):
        digits = digits[1:]
    # 9630942123456 (صفر زائد بعد مفتاح الدولة) → 963942123456
    if digits.startswith(COUNTRY_CODE):
        rest = digits[len(COUNTRY_CODE):].lstrip('0')
        if len(rest) == 9:                       # رقم سوري صحيح بعد المفتاح
            return COUNTRY_CODE + rest
        if len(digits) >= 12:                    # مفتاح دولة آخر بصيغة كاملة
            return digits
        return ''
    # رقم محلي بلا صفر ولا مفتاح دولة: 942123456 (٩ أرقام بالضبط)
    if digits.startswith('9') and len(digits) == 9:
        return COUNTRY_CODE + digits
    # أرقام أجنبية بصيغة دولية كاملة تُترك كما هي (لا نُلبسها 963)
    if len(digits) >= 11:
        return digits
    return ''


def normalize_chat_id(phone):
    """يحوّل الرقم إلى صيغة WAHA chatId. مدعوم بأشكال الإدخال كافة عبر `wa_number`."""
    number = wa_number(phone)
    return f'{number}@c.us' if number else ''


def display_phone(phone):
    """صيغة العرض المحلية المألوفة: 963942123456 → 0942123456."""
    number = wa_number(phone)
    if number.startswith(COUNTRY_CODE) and len(number) == 12:
        return '0' + number[len(COUNTRY_CODE):]
    return number


def wake_whatsapp_service():
    """طلب قراءة فقط لإيقاظ خدمة WAHA قبل بدء طابور الرسائل."""
    if not _is_configured():
        return False
    try:
        response = requests.get(
            f"{settings.WAHA_RENDER_URL.rstrip('/')}/api/sessions",
            headers={'X-Api-Key': settings.WAHA_API_KEY}, timeout=REQUEST_TIMEOUT,
        )
        if not response.ok:
            logger.warning('WhatsApp wake-up returned HTTP %s', response.status_code)
        return True  # ننتظر حتى لو فشل الطلب؛ قد يكون الخادم يبدأ الآن.
    except requests.RequestException as exc:
        logger.warning('WhatsApp wake-up request failed: %s', exc)
        return True


def send_whatsapp_text(chat_id, text):
    if not _is_configured():
        logger.warning('WhatsApp not configured - ignored message for %s', chat_id)
        return False

    url = f"{settings.WAHA_RENDER_URL}/api/sendText"
    headers = {
        "X-Api-Key": settings.WAHA_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "session": getattr(settings, "WAHA_SESSION", "taha") or "taha",
        "chatId": chat_id,
        "text": text,
    }

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
        if not response.ok:
            logger.warning('WhatsApp send failed %s: %s', response.status_code, response.text)
            return False
        return True
    except requests.RequestException as exc:
        logger.warning('WhatsApp send request error: %s', exc)
        return False


def whatsapp_number_available(chat_id):
    """
    هل الرقم مسجَّل على واتساب؟

    يعيد True/False عند نجاح الفحص، و None إن تعذّر الفحص (خدمة غير مهيّأة، أو أن WAHA
    لا يوفّر نقطة الفحص). القيمة None تعني «جرّب الإرسال» — لا نُسقط رقماً بسبب فشل الفحص.
    """
    if not _is_configured() or not chat_id:
        return None
    url = f"{settings.WAHA_RENDER_URL}/api/contacts/checkExists"
    headers = {"X-Api-Key": settings.WAHA_API_KEY, "Content-Type": "application/json"}
    try:
        response = requests.get(url, headers=headers, params={"session": getattr(settings, "WAHA_SESSION", "taha") or "taha", "phone": chat_id},
                                timeout=REQUEST_TIMEOUT)
        if not response.ok:
            return None
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning('WhatsApp check number error: %s', exc)
        return None
    for key in ('exists', 'numberExists', 'isWhatsapp', 'isWhatsApp'):
        if key in data and isinstance(data[key], bool):
            return data[key]
    return None
