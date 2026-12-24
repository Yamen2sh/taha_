"""
فترات زمنية مسمّاة يحسبها الخادم (لا النموذج): «هذا الشهر»، «الشهر الماضي»، «آخر 3 أشهر»…

لماذا؟ حين يحسب النموذج التواريخ بنفسه يخطئ أحياناً (نهاية الشهر، بداية الأسبوع، السنة الكبيسة).
فيكتفي الآن باختيار مفتاح من PERIODS، ويُحوِّله resolve_period إلى (من، إلى) بتاريخ اليوم الفعلي.
بلا اعتماد على Django حتى يُختبر بسهولة.

الأسبوع في النظام يبدأ **السبت** (مثل صفحات الحضور).
"""
import calendar
import datetime

# المفتاح ⇒ الاسم العربي (يظهر في «كيف فهمتُ سؤالك» وفي البرومت)
PERIODS = {
    'today': 'اليوم',
    'yesterday': 'أمس',
    'this_week': 'هذا الأسبوع (من السبت)',
    'last_week': 'الأسبوع الماضي',
    'last_7_days': 'آخر 7 أيام',
    'last_30_days': 'آخر 30 يوماً',
    'this_month': 'هذا الشهر',
    'last_month': 'الشهر الماضي',
    'last_3_months': 'آخر 3 أشهر',
    'last_6_months': 'آخر 6 أشهر',
    'this_year': 'هذا العام',
    'last_year': 'العام الماضي',
    'all': 'كل الفترة',
}


def _add_months(d, months):
    """يزيح التاريخ بعدد أشهر (سالب للخلف) مع قصّ اليوم لآخر يوم في الشهر الهدف."""
    index = d.year * 12 + (d.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    return datetime.date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def week_start(d):
    """بداية أسبوع النظام (السبت)."""
    return d - datetime.timedelta(days=(d.weekday() + 2) % 7)


def resolve_period(key, today):
    """
    يعيد (من، إلى) كتاريخين، أو None إن كان المفتاح «all» أو غير معروف.
    «إلى» لا يتجاوز اليوم أبداً (لا بيانات في المستقبل).
    """
    if key not in PERIODS or key == 'all':
        return None
    one = datetime.timedelta(days=1)
    if key == 'today':
        start = end = today
    elif key == 'yesterday':
        start = end = today - one
    elif key == 'this_week':
        start, end = week_start(today), today
    elif key == 'last_week':
        start = week_start(today) - datetime.timedelta(days=7)
        end = start + datetime.timedelta(days=6)
    elif key == 'last_7_days':
        start, end = today - datetime.timedelta(days=6), today
    elif key == 'last_30_days':
        start, end = today - datetime.timedelta(days=29), today
    elif key == 'this_month':
        start, end = today.replace(day=1), today
    elif key == 'last_month':
        end = today.replace(day=1) - one
        start = end.replace(day=1)
    elif key == 'last_3_months':
        start, end = _add_months(today, -3) + one, today
    elif key == 'last_6_months':
        start, end = _add_months(today, -6) + one, today
    elif key == 'this_year':
        start, end = today.replace(month=1, day=1), today
    else:                                           # last_year
        start = datetime.date(today.year - 1, 1, 1)
        end = datetime.date(today.year - 1, 12, 31)
    return start, min(end, today)


def label(key):
    return PERIODS.get(key, '')
