"""حدّ محاولات الدخول الفاشلة لكل (اسم مستخدم + عنوان)."""
import hashlib

from django.core.cache import cache

MAX_FAILURES = 10
WINDOW = 15 * 60
MESSAGE = 'محاولات دخول كثيرة — انتظر ربع ساعة ثم أعد المحاولة.'


def _key(request, username):
    # آخر عنوان في السلسلة يضيفه الوسيط (Render)، وما قبله يكتبه العميل كما يشاء
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    ip = forwarded.split(',')[-1].strip() or request.META.get('REMOTE_ADDR', '')
    raw = f'{(username or "").strip().lower()}|{ip}'
    return 'login-fail:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()


def blocked(request, username):
    return cache.get(_key(request, username), 0) >= MAX_FAILURES


def failed(request, username):
    key = _key(request, username)
    cache.set(key, cache.get(key, 0) + 1, WINDOW)


def succeeded(request, username):
    cache.delete(_key(request, username))
