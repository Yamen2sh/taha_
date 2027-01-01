"""
التقرير اليومي لطالب: حضوره وتسميعه وسبره في يوم واحد — بيانات (للواجهة) وصورة PNG (للمشاركة).

الصورة تُرسم في الخادم حتى تكون واحدة في الموقع والتطبيق. تشكيل العربية بنفس مكتبتي تقرير PDF
(arabic-reshaper + python-bidi)، وخط DejaVu لأنه يحوي كل أشكال الحروف.
"""
import io
import os

from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont

from .models import Attendance, Recitation, Sabr

_FONT_DIR = os.path.join(os.path.dirname(__file__), 'static', 'halaqat', 'fonts')
_DAYS = ['الإثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']
_STATUS_COLORS = {'present': '#2f7a4a', 'late': '#C9752F', 'excused': '#B8861F', 'absent': '#B5544B'}


def data(student, day):
    """بيانات التقرير (JSON جاهز). سجل «المُسرَد له» يظهر لكن لا يدخل في المجاميع."""
    attendance = Attendance.objects.filter(student=student, date=day).first()
    recitations, pages, naqarat, raddat = [], 0, 0, 0
    for r in Recitation.objects.filter(student=student, date=day).order_by('id'):
        listener = r.partner_role == 'listener'
        if not listener:
            naqarat += r.naqarat
            raddat += r.raddat
            if r.kind != 'reading':
                pages += r.page_amount or 0
        recitations.append({
            'range': r.range_display, 'kind': r.kind, 'kind_display': r.get_kind_display(),
            'grade_display': r.get_grade_display() if r.grade else '',
            'naqarat': r.naqarat, 'raddat': r.raddat,
            'partner_name': r.partner_name, 'partner_role': r.partner_role, 'notes': r.notes_display,
        })
    sabr = [{'notes': s.notes} for s in Sabr.objects.filter(student=student, date=day).order_by('id')]
    return {
        'student': {'id': student.id, 'name': student.name,
                    'circle': student.circle.name if student.circle_id else ''},
        'date': day.isoformat(), 'weekday': _DAYS[day.weekday()],
        'attendance': ({'status': attendance.status, 'status_display': attendance.get_status_display()}
                       if attendance else None),
        'recitations': recitations, 'sabr': sabr,
        'totals': {'pages': int(pages) if pages == int(pages) else round(pages, 2),
                   'naqarat': naqarat, 'raddat': raddat},
    }


# ── الرسم ────────────────────────────────────────────────────
def _shaper():
    """(دالة التشكيل، خيارات الخط، خيارات الرسم)."""
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
    except ImportError:                       # بديل: تشكيل Pillow نفسه (libraqm)
        return str, {}, {'direction': 'rtl'}
    reshaper = arabic_reshaper.ArabicReshaper(configuration={
        'ARABIC LIGATURE ALLAH': False, 'ARABIC LIGATURE SALLALLAHOU ALAYHE WASALLAM': False})
    return (lambda t: get_display(reshaper.reshape(str(t))),
            {'layout_engine': ImageFont.Layout.BASIC}, {})


def render_png(report):
    shape, font_opts, draw_opts = _shaper()
    width, pad = 1080, 56
    inner = width - 2 * pad

    def font(size, bold=False):
        name = 'DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
        return ImageFont.truetype(os.path.join(_FONT_DIR, name), size, **font_opts)

    title, head, body, small = font(48, True), font(34, True), font(30), font(25)
    probe = ImageDraw.Draw(Image.new('RGB', (1, 1)))

    def wrap(text, f, max_width):
        lines = []
        for paragraph in str(text).splitlines() or ['']:
            line = ''
            for word in paragraph.split():
                trial = f'{line} {word}'.strip()
                if line and probe.textlength(shape(trial), font=f, **draw_opts) > max_width:
                    lines.append(line)
                    line = word
                else:
                    line = trial
            lines.append(line)
        return lines

    # كل عنصر: (ارتفاع، دالة رسم) ⇒ يُحسب طول الصورة أولاً ثم تُرسم
    blocks = []

    def text(value, f=body, color='#4A3420', gap=12):
        for line in wrap(value, f, inner):
            height = f.size + gap
            blocks.append((height, lambda d, y, line=line, f=f, color=color: d.text(
                (width - pad, y), shape(line), font=f, fill=color, anchor='ra', **draw_opts)))

    def space(height):
        blocks.append((height, lambda d, y: None))

    def section(name):
        space(22)
        blocks.append((4, lambda d, y: d.rectangle([pad, y, width - pad, y + 2], fill='#E8D5B7')))
        space(18)
        text(name, head, '#8C5F33', gap=18)

    section('الحضور')
    att = report['attendance']
    text(att['status_display'] if att else 'لم يُسجَّل', head,
         _STATUS_COLORS.get(att['status']) if att else '#9c8a71')

    section('التسميع')
    if not report['recitations']:
        text('لا يوجد تسميع في هذا اليوم', color='#9c8a71')
    for item in report['recitations'][:20]:
        text(f"• {item['range']}", body)
        parts = [item['kind_display']]
        if item['grade_display']:
            parts.append(item['grade_display'])
        if item['partner_role'] == 'listener':
            parts.append(f"استمع لسرد {item['partner_name']}")
        else:
            if item['partner_name']:
                parts.append(f"سرد مع {item['partner_name']}")
            parts += [f"النقرات: {item['naqarat']}", f"الردّات: {item['raddat']}"]
        text(' · '.join(parts), small, '#8a7862')
        if item['notes']:
            text(item['notes'], small, '#8a7862')
        space(8)
    if report['recitations']:
        totals = report['totals']
        text(f"المجموع: الصفحات {totals['pages']} · النقرات {totals['naqarat']} · "
             f"الردّات {totals['raddat']}", small, '#2f7a4a')

    section('السبر')
    if not report['sabr']:
        text('لا يوجد سبر في هذا اليوم', color='#9c8a71')
    for item in report['sabr'][:10]:
        text(f"• {(item['notes'] or 'سبر مسجَّل')[:600]}")

    top = 260
    height = top + sum(h for h, _ in blocks) + 70
    image = Image.new('RGB', (width, height), '#FAF7F2')
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width, 220], fill='#8C5F33')
    subtitle = ' · '.join(x for x in (report['student']['circle'], report['weekday'], report['date']) if x)
    name = wrap(report['student']['name'], title, inner)[0]
    for y, value, f, color in ((30, 'مسجد طه — تقرير الإنجاز اليومي', small, '#F1E9DD'),
                               (80, name, title, '#FFFFFF'), (160, subtitle, small, '#F1E9DD')):
        draw.text((width - pad, y), shape(value), font=f, fill=color, anchor='ra', **draw_opts)
    y = top
    for block_height, paint in blocks:
        paint(draw, y)
        y += block_height

    out = io.BytesIO()
    image.save(out, 'PNG', optimize=True)
    return out.getvalue()


def parse_day(raw):
    """YYYY-MM-DD غير مستقبلي، أو اليوم إن غاب. يعيد None للصيغة غير الصالحة."""
    import datetime
    today = timezone.localdate()
    if not raw:
        return today
    try:
        return min(datetime.date.fromisoformat(raw), today)
    except ValueError:
        return None
