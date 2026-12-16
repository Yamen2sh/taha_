"""
إنشاء تقارير PDF عربية (من اليمين لليسار) لصفحة الإحصائيات.

يعتمد على:
  - reportlab           : بناء ملف PDF
  - arabic-reshaper     : وصل أحرف العربية (الأشكال الأولية/الوسطى/النهائية)
  - python-bidi         : ترتيب النص ثنائي الاتجاه (عربي + أرقام)
  - خط DejaVu Sans المرفق في static/halaqat/fonts (يدعم العربية، ومدمج في المشروع
    حتى يعمل على Render دون الحاجة لخطوط النظام)
"""
import io
import os

from django.utils import timezone

import arabic_reshaper
from bidi.algorithm import get_display
from reportlab.graphics.shapes import Drawing, Rect, String, Line
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate, Frame, PageTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether,
)
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_RIGHT

FONT = 'ArabicSans'
FONT_BOLD = 'ArabicSans-Bold'
_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'halaqat', 'fonts')

GOLD = colors.HexColor('#B17F4A')
INK = colors.HexColor('#4A3420')
SOFT = colors.HexColor('#FAF7F2')
LINE = colors.HexColor('#E8D5B7')
C_PRESENT = colors.HexColor('#5A9367')
C_LATE = colors.HexColor('#D9A441')
C_ABSENT = colors.HexColor('#B5544B')
C_EXCUSED = colors.HexColor('#6B8CAE')

MONTHS_AR = ['يناير', 'فبراير', 'مارس', 'أبريل', 'مايو', 'يونيو',
             'يوليو', 'أغسطس', 'سبتمبر', 'أكتوبر', 'نوفمبر', 'ديسمبر']

PAGE_W, PAGE_H = A4
MARGIN = 40
CONTENT_W = PAGE_W - 2 * MARGIN      # ≈ 515pt

_fonts_ready = False


def _register_fonts():
    global _fonts_ready
    if _fonts_ready:
        return
    # خط «دبي» (Dubai) لتقارير PDF، مع الرجوع لـ DejaVu إن تعذّر تحميله
    try:
        pdfmetrics.registerFont(TTFont(FONT, os.path.join(_FONT_DIR, 'DUBAI-REGULAR.TTF')))
        pdfmetrics.registerFont(TTFont(FONT_BOLD, os.path.join(_FONT_DIR, 'DUBAI-MEDIUM.TTF')))
        _load_cmap(os.path.join(_FONT_DIR, 'DUBAI-REGULAR.TTF'))
    except Exception:
        pdfmetrics.registerFont(TTFont(FONT, os.path.join(_FONT_DIR, 'DejaVuSans.ttf')))
        pdfmetrics.registerFont(TTFont(FONT_BOLD, os.path.join(_FONT_DIR, 'DejaVuSans-Bold.ttf')))
    _fonts_ready = True


_FONT_CMAP = None
_FALLBACK_MAP = {}


def _load_cmap(path):
    """
    خط دبي لا يحوي «الأشكال المعزولة» من Presentation Forms-B (مثل ﺍ ﺏ ﺓ)،
    لكنه يحوي الحرف الأساسي نفسه (ا ب ة) وهو مطابق شكلاً؛ نحوّل إليه عند الحاجة.
    """
    global _FONT_CMAP, _FALLBACK_MAP
    import unicodedata
    from reportlab.pdfbase.ttfonts import TTFontFile
    _FONT_CMAP = set(TTFontFile(path).charToGlyph.keys())
    for cp in list(range(0xFB50, 0xFE00)) + list(range(0xFE70, 0xFF00)):
        if cp in _FONT_CMAP:
            continue
        dec = unicodedata.decomposition(chr(cp))
        if dec.startswith('<'):
            parts = dec.split()[1:]
            try:
                base = ''.join(chr(int(x, 16)) for x in parts)
            except ValueError:
                continue
            if all(ord(ch) in _FONT_CMAP for ch in base):
                _FALLBACK_MAP[cp] = base


# رمزا ligature للفظ الجلالة و«صلى الله عليه وسلم» (Presentation Forms-A) غير موجودين في
# بعض الخطوط فيظهران كمربع ☐؛ نعطّلهما ليُكتب النص حرفاً حرفاً (مع إبقاء وصل «لا» الصحيح).
_reshaper = arabic_reshaper.ArabicReshaper(configuration={
    'ARABIC LIGATURE ALLAH': False,
    'ARABIC LIGATURE SALLALLAHOU ALAYHE WASALLAM': False,
})


def ar(text):
    """يجهّز نص عربي للعرض: وصل الأحرف ثم ترتيب الاتجاه."""
    out = get_display(_reshaper.reshape(str(text)))
    if _FALLBACK_MAP:
        out = out.translate(_FALLBACK_MAP)
    return out


def _fit(text, font, size, max_width):
    """يقصّ النص الطويل بـ … حتى لا يتجاوز عرض العمود (لا التفاف في الجداول)."""
    text = str(text)
    if pdfmetrics.stringWidth(ar(text), font, size) <= max_width:
        return text
    while len(text) > 1 and pdfmetrics.stringWidth(ar(text + '…'), font, size) > max_width:
        text = text[:-1]
    return text + '…'


def _pct(v):
    return f'{v}%' if v is not None else '—'


def _month_label(first):
    return f'{MONTHS_AR[first.month - 1]} {first.year}'


# ---------------------------------------------------------------- جداول

def _rtl_table(header, rows, widths, name_cols=(0,), header_colors=None, size=9):
    """
    جدول من اليمين لليسار: العمود المنطقي الأول يظهر في أقصى اليمين.
    header_colors: {index: color} لتلوين رؤوس أعمدة معيّنة (فهرس منطقي).
    """
    n = len(header)

    def prep(row, is_header=False):
        cells = []
        for i, c in enumerate(row):
            if i in name_cols and not is_header:
                c = _fit(c, FONT, size, widths[i] - 10)
            cells.append(ar(c) if isinstance(c, str) else str(c))
        return cells[::-1]                      # عكس الترتيب ليبدأ العمود الأول من اليمين

    data = [prep(header, True)] + [prep(r) for r in rows]
    t = Table(data, colWidths=widths[::-1], repeatRows=1)
    style = [
        ('FONTNAME', (0, 0), (-1, -1), FONT),
        ('FONTNAME', (0, 0), (-1, 0), FONT_BOLD),
        ('FONTSIZE', (0, 0), (-1, -1), size),
        ('TEXTCOLOR', (0, 0), (-1, -1), INK),
        ('BACKGROUND', (0, 0), (-1, 0), GOLD),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, SOFT]),
        ('LINEBELOW', (0, 0), (-1, -1), 0.4, LINE),
        ('BOX', (0, 0), (-1, -1), 0.6, LINE),
    ]
    for i in name_cols:
        style.append(('ALIGN', (n - 1 - i, 1), (n - 1 - i, -1), 'RIGHT'))
        style.append(('RIGHTPADDING', (n - 1 - i, 0), (n - 1 - i, -1), 8))
    for i, col in (header_colors or {}).items():
        style.append(('BACKGROUND', (n - 1 - i, 0), (n - 1 - i, 0), col))
    t.setStyle(TableStyle(style))
    return t


def _heading(text, size=13):
    st = ParagraphStyle('h', fontName=FONT_BOLD, fontSize=size, leading=size + 6,
                        alignment=TA_RIGHT, textColor=INK, spaceBefore=8, spaceAfter=5, keepWithNext=1)
    return Paragraph(ar(text), st)


def _line(text, size=9.5, color=INK, keep=False):
    st = ParagraphStyle('l', fontName=FONT, fontSize=size, leading=size + 5,
                        alignment=TA_RIGHT, textColor=color,
                        keepWithNext=1 if keep else 0, spaceAfter=3 if keep else 0)
    return Paragraph(ar(text), st)


def _banner(text, width=CONTENT_W):
    t = Table([[ar(text)]], colWidths=[width])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), GOLD),
        ('TEXTCOLOR', (0, 0), (-1, -1), colors.white),
        ('FONTNAME', (0, 0), (-1, -1), FONT_BOLD),
        ('FONTSIZE', (0, 0), (-1, -1), 15),
        ('ALIGN', (0, 0), (-1, -1), 'RIGHT'),
        ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ('TOPPADDING', (0, 0), (-1, -1), 11),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 11),
    ]))
    return t


# ---------------------------------------------------------------- الرسم اليومي

def _daily_chart(days):
    """أعمدة مكدّسة 100% لكل يوم/أسبوع/شهر؛ الأقدم عند اليمين (اتجاه عربي)."""
    H = 125
    base, top_pad, side = 22, 14, 22
    plot_h = H - base - top_pad
    d = Drawing(CONTENT_W, H)
    n = len(days)
    slot = (CONTENT_W - 2 * side) / max(n, 1)
    bar_w = slot * 0.68
    every = max(1, -(-n // 31))

    for v in (0, 50, 100):
        y = base + v / 100 * plot_h
        d.add(Line(side, y, CONTENT_W - side, y, strokeColor=LINE, strokeWidth=0.5))
        d.add(String(side - 3, y - 2, f'{v}%', fontName=FONT, fontSize=6, fillColor=colors.grey, textAnchor='end'))

    for i, day in enumerate(days):
        x = CONTENT_W - side - (i + 1) * slot + (slot - bar_w) / 2
        y = base
        total = day['total']
        if total:
            for key, col in (('present', C_PRESENT), ('late', C_LATE),
                             ('absent', C_ABSENT), ('excused', C_EXCUSED)):
                h = day[key] / total * plot_h
                if h > 0:
                    d.add(Rect(x, y, bar_w, h, fillColor=col, strokeColor=None))
                    y += h
        else:
            d.add(Rect(x, y, bar_w, plot_h, fillColor=SOFT, strokeColor=None))
        if i % every == 0:
            d.add(String(x + bar_w / 2, base - 10, ar(day['label']), fontName=FONT, fontSize=6,
                         fillColor=INK, textAnchor='middle'))
    return d


def _legend():
    items = [('حاضر', C_PRESENT), ('تأخر', C_LATE), ('غياب', C_ABSENT), ('إذن', C_EXCUSED)]
    d = Drawing(CONTENT_W, 14)
    x = CONTENT_W - 6
    for label, col in items:
        d.add(Rect(x - 12, 3, 12, 6, fillColor=col, strokeColor=None))
        text = ar(label)
        d.add(String(x - 16, 3, text, fontName=FONT, fontSize=8, fillColor=INK, textAnchor='end'))
        x -= 16 + pdfmetrics.stringWidth(text, FONT, 8) + 16
    return d


# ---------------------------------------------------------------- الأقسام

def _p(v):
    return f'{v}%'


def _short_month(col):
    """«أكتوبر 26» بدل «أكتوبر 2026» لتتّسع ترويسة العمود."""
    y, m = col['key'].split('-')
    return f'{MONTHS_AR[int(m) - 1]} {y[2:]}'


def _monthly_people_section(kind, st):
    """
    «متوسط الحضور حسب الأشهر» لكل فرد: المتوسط الكامل ثم عمود لكل شهر ميلادي.
    تُقسَّم الأشهر على جداول متتابعة (5 أشهر لكل جدول) كي تبقى الأعمدة مقروءة على صفحة A4 طولية.
    """
    cols = st.get('month_cols') or []
    people = st.get('people') or []
    if not cols or not people:
        return []
    avg_months = (st.get('people_avg') or {}).get('months') or []
    avg_rate = (st.get('people_avg') or {}).get('rate')
    students = kind == 'students'
    out = [_line('متوسط حضور الطلاب حسب الأشهر (الكامل = متوسط الفترة كلها)' if students
                 else 'متوسط حضور الكادر حسب الأشهر (الكامل = متوسط الفترة كلها)', 10.5, keep=True)]
    step, mw = 5, 53
    for i in range(0, len(cols), step):
        idx = list(range(i, min(i + step, len(cols))))
        header = (['الطالب', 'الحلقة'] if students else ['الاسم']) + ['الكامل'] + [_short_month(cols[j]) for j in idx]
        rows = []
        for p in people:
            months = p.get('months') or []
            cells = [(_pct(months[j]['rate']) if j < len(months) and months[j] else '—') for j in idx]
            rows.append([p['name']] + ([p['sub']] if students else []) + [_pct(p['rate'])] + cells)
        rows.append(['متوسط الكل'] + (['—'] if students else []) + [_pct(avg_rate)] +
                    [_pct(avg_months[j]) if j < len(avg_months) else '—' for j in idx])
        widths = ([112, 80, 58] if students else [150, 58]) + [mw] * len(idx)
        out.append(_rtl_table(header, rows, widths, name_cols=(0, 1) if students else (0,), size=8.5))
        out.append(Spacer(1, 8))
    return out


def _population_section(kind, title, st):
    """kind: 'students' | 'staff' — كل القيم نسب مئوية من مجموع السجلات."""
    out = [_heading(title, 14)]
    if st['total'] == 0:
        out.append(_line('لا توجد سجلات حضور في هذه الفترة ضمن الفلاتر المحددة.', color=colors.grey))
        out.append(Spacer(1, 8))
        return out

    # الملخص
    out.append(_rtl_table(
        ['نسبة الحضور', 'العدد', 'أيام الدوام', 'حاضر', 'تأخر', 'غائب', 'إذن'],
        [[_pct(st['rate']), st['people_total'], st['session_days'], _p(st['pct_present']), _p(st['pct_late']),
          _p(st['pct_absent']), _p(st['pct_excused'])]],
        [85, 65, 70, 74, 74, 74, 73], name_cols=(),
        header_colors={3: C_PRESENT, 4: C_LATE, 5: C_ABSENT, 6: C_EXCUSED}, size=10))
    out.append(Spacer(1, 10))

    if st.get('monthly'):
        rows = [[m['label'], _pct(m['rate']), _p(m['pct_present']), _p(m['pct_late']), _p(m['pct_absent']),
                 _p(m['pct_excused']), m['total']] for m in st['monthly']]
        if len(st['monthly']) > 1 and st.get('monthly_avg'):
            a = st['monthly_avg']
            rows.append(['المتوسط الشهري', _pct(a['rate']), _p(a['pct_present']), _p(a['pct_late']),
                         _p(a['pct_absent']), _p(a['pct_excused']), a['total']])
        rows.append(['المجمل للفترة', _pct(st['rate']), _p(st['pct_present']), _p(st['pct_late']),
                     _p(st['pct_absent']), _p(st['pct_excused']), st['total']])
        out.append(_line('التفصيل الشهري', 10.5, keep=True))
        out.append(_rtl_table(['الشهر', 'نسبة الحضور', 'حاضر', 'تأخر', 'غائب', 'إذن', 'السجلات'], rows,
                              [115, 70, 62, 62, 62, 62, 82],
                              header_colors={2: C_PRESENT, 3: C_LATE, 4: C_ABSENT, 5: C_EXCUSED}))
        out.append(Spacer(1, 10))

    mode_lbl = {'day': 'اليومي', 'week': 'الأسبوعي', 'month': 'الشهري'}[st['chart_mode']]
    out.append(KeepTogether([_line(f'توزّع الحضور {mode_lbl} (٪)', 10.5), Spacer(1, 3),
                             _daily_chart(st['chart']), _legend()]))
    out.append(Spacer(1, 8))

    out.append(_line('حسب المصدر', 10.5, keep=True))
    out.append(_rtl_table(
        ['المصدر', 'نسبة الحضور', 'حاضر', 'تأخر', 'غائب', 'إذن'],
        [[r['label'], _pct(r['rate']), _p(r['pct_present']), _p(r['pct_late']), _p(r['pct_absent']), _p(r['pct_excused'])]
         for r in st['sources']],
        [195, 70, 62, 62, 62, 64], header_colors={2: C_PRESENT, 3: C_LATE, 4: C_ABSENT, 5: C_EXCUSED}))
    out.append(Spacer(1, 10))

    out.extend(_monthly_people_section(kind, st))

    if kind == 'students':
        out.append(_line(f'سجل الطلاب ({st["people_total"]} طالب)', 10.5, keep=True))
        out.append(_rtl_table(
            ['الاسم', 'الحلقة', 'العمر', 'السبر', 'الحضور', 'عن حلقته', 'حاضر', 'تأخر', 'غائب', 'إذن', 'لم يُسجَّل'],
            [[p['name'], p['sub'], p.get('age') if p.get('age') is not None else '—', p.get('sabr', 0), _pct(p['rate']),
              f"{p['diff']:+d}" if p.get('diff') is not None else '—',
              _p(p['pct_present']), _p(p['pct_late']), _p(p['pct_absent']), _p(p['pct_excused']), _p(p['pct_unrecorded'])]
             for p in st['people']],
            [104, 78, 28, 28, 40, 42, 38, 38, 38, 36, 45], name_cols=(0, 1),
            header_colors={6: C_PRESENT, 7: C_LATE, 8: C_ABSENT, 9: C_EXCUSED}))
    else:
        out.append(_line(f'سجل الكادر ({st["people_total"]})', 10.5, keep=True))
        out.append(_rtl_table(
            ['الاسم', 'الحضور', 'عن الكادر', 'حاضر', 'تأخر', 'غائب', 'إذن', 'لم يُسجَّل'],
            [[p['name'], _pct(p['rate']), f"{p['diff']:+d}" if p.get('diff') is not None else '—',
              _p(p['pct_present']), _p(p['pct_late']), _p(p['pct_absent']), _p(p['pct_excused']), _p(p['pct_unrecorded'])]
             for p in st['people']],
            [165, 50, 50, 50, 50, 50, 50, 50],
            header_colors={3: C_PRESENT, 4: C_LATE, 5: C_ABSENT, 6: C_EXCUSED}))
    out.append(Spacer(1, 14))
    return out


def _sabr_section(sb):
    out = [_heading('السبر', 14)]
    out.append(_rtl_table(
        ['عدد مرات السبر', 'نسبة الطلاب الذين سُبِروا', 'سُبِروا / الطلاب', 'متوسط لكل طالب'],
        [[sb['count'], f"{sb['pct']}%", f"{sb['done']} / {sb['students']}", sb['avg']]],
        [120, 150, 125, 120], name_cols=(), size=10))
    out.append(Spacer(1, 8))
    if sb['circles']:
        out.append(_line('حسب الحلقة', 10.5, keep=True))
        out.append(_rtl_table(['الحلقة', 'الطلاب', 'سُبِروا', 'النسبة', 'مرات السبر'],
                              [[r['label'], r['students'], r['done'], f"{r['pct']}%", r['count']] for r in sb['circles']],
                              [195, 75, 75, 85, 85]))
    out.append(Spacer(1, 14))
    return out


# ---------------------------------------------------------------- الدالة الرئيسية

def build_stats_pdf(ctx):
    """يبني تقرير PDF من سياق الإحصائيات (_stats_context) ويعيد bytes."""
    _register_fonts()
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(PAGE_W / 2, 22, ar(f'صفحة {doc.page}'))
        canvas.drawRightString(PAGE_W - MARGIN, 22, ar('مسجد طه — تقرير الإحصائيات'))
        canvas.setStrokeColor(LINE)
        canvas.line(MARGIN, 34, PAGE_W - MARGIN, 34)
        canvas.restoreState()

    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=MARGIN, bottomMargin=48,
                          title='تقرير إحصائيات مسجد طه', author='مسجد طه')
    doc.addPageTemplates([PageTemplate(
        id='main', onPage=footer,
        frames=[Frame(MARGIN, 48, CONTENT_W, PAGE_H - MARGIN - 48, id='f',
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)])])

    who_label = {'students': 'الطلاب فقط', 'staff': 'الكادر فقط', 'both': 'الطلاب والكادر'}[ctx['who']]
    if ctx['circle']:
        scope_label = f"حلقة {ctx['circle'].name}"
    elif ctx.get('limited_to_circles'):
        scope_label = 'الحلقات المتاحة وسجلات طلابها في الدورات'
    else:
        scope_label = 'كامل المسجد (حلقات + دورات + تفقد عام)'
    now = timezone.localtime()                      # توقيت الرياض لا توقيت الخادم (UTC)

    story = [
        _banner('تقرير إحصائيات الحضور — مسجد طه'),
        Spacer(1, 8),
        _line(f"الفترة: من {ctx['start']:%Y-%m-%d} إلى {ctx['end']:%Y-%m-%d}", 10.5),
        _line(f'النطاق: {scope_label}', 10.5),
        _line(f'الفئة: {who_label}', 10.5),
        *([_line('العمر: ' + ' '.join(x for x in (
            f"من {ctx['age_min']}" if ctx.get('age_min') is not None else '',
            f"إلى {ctx['age_max']}" if ctx.get('age_max') is not None else '') if x), 10.5)]
          if ctx.get('age_min') is not None or ctx.get('age_max') is not None else []),
        _line(f"تاريخ إنشاء التقرير: {now:%Y-%m-%d %H:%M}", 8.5, colors.grey),
        _line('نسبة حضور الفرد = (حاضر + تأخر) ÷ (أيام دوام رفاقه − الإذن)؛ الأيام غير المسجّلة له تخفض نسبته.', 8.5, colors.grey),
        Spacer(1, 6),
    ]
    if ctx['students_stats'] is not None:
        story += _population_section('students', 'الطلاب', ctx['students_stats'])
    if ctx.get('sabr_stats'):
        story += _sabr_section(ctx['sabr_stats'])
    if ctx['staff_stats'] is not None:
        story += _population_section('staff', 'الكادر', ctx['staff_stats'])

    doc.build(story)
    return buf.getvalue()


# ---------------------------------------------------------------- جدول المساعد الإحصائي

def _cell_text(v, kind):
    if v is None:
        return '—'
    return f'{v}%' if kind == 'pct' else str(v)


def _wrap_logical(text, font, size, width, max_lines=None):
    """يلفّ نصاً عربياً على أسطر بالترتيب المنطقي (كل سطر يُرسم لاحقاً بـ ar() مستقلاً فيبقى الترتيب صحيحاً)."""
    words, lines, cur = str(text).split(), [], ''
    for w in words:
        t = (cur + ' ' + w).strip()
        if cur and pdfmetrics.stringWidth(ar(t), font, size) > width:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    lines = lines or ['']
    return lines[:max_lines] if max_lines else lines


def build_table_pdf(result):
    """
    PDF لجدول نتيجة المساعد الإحصائي (من اليمين لليسار). يتحوّل تلقائياً إلى صفحة أفقية عند كثرة الأعمدة،
    ويقسّم الأعمدة الكثيرة جداً على عدة جداول مع تكرار الأعمدة النصيّة الأولى.
    result: {title, understood, columns:[{key,label,kind}], rows, summary, notes, period}
    """
    _register_fonts()
    cols, rows, summary = result['columns'], result['rows'], result.get('summary')
    wide = len(cols) > 7
    pagesize = landscape(A4) if wide else A4
    pw, ph = pagesize
    content_w = pw - 2 * MARGIN
    size = 8.5 if len(cols) > 10 else 9
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(pw / 2, 22, ar(f'صفحة {doc.page}'))
        canvas.drawRightString(pw - MARGIN, 22, ar('مسجد طه — المساعد الإحصائي'))
        canvas.setStrokeColor(LINE)
        canvas.line(MARGIN, 34, pw - MARGIN, 34)
        canvas.restoreState()

    doc = BaseDocTemplate(buf, pagesize=pagesize, leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=MARGIN, bottomMargin=48, title=result['title'], author='مسجد طه')
    doc.addPageTemplates([PageTemplate(
        id='main', onPage=footer,
        frames=[Frame(MARGIN, 48, content_w, ph - MARGIN - 48, id='f',
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)])])

    story = [_banner(result['title'], content_w), Spacer(1, 8)]
    for part in str(result.get('understood') or '').split(' · '):
        if part.strip():
            story.append(_line(part.strip(), 10))
    story.append(_line(f'تاريخ إنشاء التقرير: {timezone.localtime():%Y-%m-%d %H:%M}', 8.5, colors.grey))
    story.append(Spacer(1, 8))

    lead = [i for i, c in enumerate(cols) if c['kind'] == 'text']
    rest = [i for i in range(len(cols)) if i not in lead]
    max_cols = 14 if wide else 8
    per_table = max(1, max_cols - len(lead))
    chunks = [rest[i:i + per_table] for i in range(0, len(rest), per_table)] or [[]]

    def natural_width(i):
        c = cols[i]
        texts = [_cell_text(r[i], c['kind']) for r in rows[:150]] + ([_cell_text(summary[i], c['kind'])] if summary else [])
        body = max([pdfmetrics.stringWidth(ar(t), FONT, size) for t in texts] + [20])
        head = max(pdfmetrics.stringWidth(ar(w), FONT_BOLD, size) for w in str(c['label']).split() or [''])
        w = max(body, head) + 14
        return min(max(w, 38), 160 if c['kind'] == 'text' else 70)

    for chunk in chunks:
        idx = lead + chunk
        widths = [natural_width(i) for i in idx]
        total = sum(widths)
        if total > content_w:
            widths = [w * content_w / total for w in widths]
        elif total < content_w * 0.7:
            widths = [w * min(1.35, content_w * 0.9 / total) for w in widths]

        def head_cell(i, w):
            lines = _wrap_logical(cols[i]['label'], FONT_BOLD, size, w - 8)
            return '\n'.join(ar(x) for x in lines)

        def data_cell(i, v, w):
            c = cols[i]
            if c['kind'] == 'text':
                return ar(_fit(v if v is not None else '—', FONT, size, w - 10))
            return _cell_text(v, c['kind'])

        header = [head_cell(i, w) for i, w in zip(idx, widths)]
        body = [[data_cell(i, r[i], w) for i, w in zip(idx, widths)] for r in rows]
        if summary:
            body.append([data_cell(i, summary[i], w) for i, w in zip(idx, widths)])
        data = [header[::-1]] + [r[::-1] for r in body]
        t = Table(data, colWidths=widths[::-1], repeatRows=1)
        style = [
            ('FONTNAME', (0, 0), (-1, -1), FONT), ('FONTNAME', (0, 0), (-1, 0), FONT_BOLD),
            ('FONTSIZE', (0, 0), (-1, -1), size), ('TEXTCOLOR', (0, 0), (-1, -1), INK),
            ('BACKGROUND', (0, 0), (-1, 0), GOLD), ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LINEBELOW', (0, 0), (-1, -1), 0.4, LINE), ('BOX', (0, 0), (-1, -1), 0.6, LINE),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1 - (1 if summary else 0)), [colors.white, SOFT]),
        ]
        n = len(idx)
        for pos, i in enumerate(idx):
            if cols[i]['kind'] == 'text':
                style.append(('ALIGN', (n - 1 - pos, 1), (n - 1 - pos, -1), 'RIGHT'))
                style.append(('RIGHTPADDING', (n - 1 - pos, 0), (n - 1 - pos, -1), 8))
        if summary:
            style += [('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#F1E6D3')),
                      ('FONTNAME', (0, -1), (-1, -1), FONT_BOLD), ('LINEABOVE', (0, -1), (-1, -1), 1, GOLD)]
        t.setStyle(TableStyle(style))
        story.append(t)
        story.append(Spacer(1, 10))

    for note in result.get('notes') or []:
        for ln in _wrap_logical(note, FONT, 8.5, content_w - 6):
            story.append(_line(ln, 8.5, colors.grey))

    doc.build(story)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════
#  تصدير لوحة الفرز: ورقة «كامل الحلقات» (PDF) وجدول Excel
#  الشكل مطابق لورقة لوحة الحضور: بطاقة لكل حلقة (الأستاذ، عدد الطلاب)،
#  ثم جدول أسماء مرتّب — من اليمين لليسار.
# ══════════════════════════════════════════════════════════════════════════

def _circle_card(c, width):
    """بطاقة رأس الحلقة: الاسم + الأستاذ + عدد الطلاب (بإطار ذهبي كالواجهة)."""
    teacher = c.get('teacher') or 'بلا أستاذ'
    n = c.get('count', 0)
    inner = Table([
        [ar(c.get('name') or '')],
        [ar(f'الأستاذ: {teacher}')],
        [ar(f'{n} طالب')],
    ], colWidths=[width - 24])
    inner.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, 0), FONT_BOLD),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('TEXTCOLOR', (0, 0), (-1, 0), INK),
        ('FONTNAME', (0, 1), (-1, -1), FONT),
        ('FONTSIZE', (0, 1), (-1, -1), 9),
        ('TEXTCOLOR', (0, 1), (-1, -1), colors.HexColor('#7A6650')),
        ('ALIGN', (0, 0), (-1, -1), 'RIGHT'),
        ('TOPPADDING', (0, 0), (-1, -1), 1),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
    ]))
    box = Table([[inner]], colWidths=[width])
    box.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 1.1, GOLD),
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#FFFDF9')),
        ('LEFTPADDING', (0, 0), (-1, -1), 12),
        ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ('TOPPADDING', (0, 0), (-1, -1), 9),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
    ]))
    return box


def build_sort_pdf(data):
    """
    ورقة «كامل الحلقات» من لوحة الفرز — bytes.
    data = {
      'circles': [{'name','teacher','count','students':[{'name','page','birth_year','state'}]}],
      'waiting': [{...}], 'withdrawn': [{...}], 'date': date, 'total': int,
    }
    """
    _register_fonts()
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(PAGE_W / 2, 22, ar(f'صفحة {doc.page}'))
        canvas.drawRightString(PAGE_W - MARGIN, 22, ar('مسجد طه — كامل الحلقات'))
        canvas.setStrokeColor(LINE)
        canvas.line(MARGIN, 34, PAGE_W - MARGIN, 34)
        canvas.restoreState()

    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=MARGIN, bottomMargin=48,
                          title='كامل الحلقات — مسجد طه', author='مسجد طه')
    doc.addPageTemplates([PageTemplate(
        id='main', onPage=footer,
        frames=[Frame(MARGIN, 48, CONTENT_W, PAGE_H - MARGIN - 48, id='f',
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)],
    )])

    story = [_banner('كامل الحلقات — فرز الطلاب'), Spacer(1, 8)]
    day = data.get('date') or timezone.localdate()
    story.append(_line(f'التاريخ: {day.isoformat()}   ·   الحلقات: {len(data.get("circles") or [])}'
                       f'   ·   الطلاب: {data.get("total", 0)}'
                       f'   ·   قائمة الانتظار: {len(data.get("waiting") or [])}', size=9.5))
    story.append(Spacer(1, 10))

    circles = [c for c in (data.get('circles') or []) if c.get('students')]
    if not circles:
        story.append(_line('لا توجد حلقات فيها طلاب.'))
    for c in circles:
        story.append(KeepTogether([_circle_card(c, CONTENT_W)]))
        story.append(Spacer(1, 6))
        rows = []
        for i, s in enumerate(c['students'], 1):
            rows.append([i, s.get('name') or '', s.get('page') or '—',
                         s.get('birth_year') or '—', s.get('state') or '—'])
        story.append(_rtl_table(
            ['م', 'اسم الطالب', 'آخر صفحة', 'سنة الميلاد', 'الحالة'],
            rows, [26, 250, 75, 75, 89], name_cols=(1,), size=9))
        story.append(Spacer(1, 14))

    # قائمة الانتظار والمفصولون — إن وُجدا
    for key, title, extra in (('waiting', 'قائمة الانتظار', 'بلا حلقة — لا سجلات حضور أو غياب'),
                              ('withdrawn', 'المفصولون', 'سجلاتهم محفوظة')):
        items = data.get(key) or []
        if not items:
            continue
        story.append(_heading(title, size=11.5))
        story.append(_line(extra, size=8.5, color=colors.HexColor('#7A6650')))
        rows = [[i, s.get('name') or '', s.get('since') or '—', s.get('attendance', '—')]
                for i, s in enumerate(items, 1)]
        story.append(_rtl_table(['م', 'اسم الطالب', 'التاريخ', 'سجلات الحضور'],
                                rows, [26, 300, 90, 99], name_cols=(1,), size=9))
        story.append(Spacer(1, 10))

    doc.build(story)
    return buf.getvalue()


def sort_xlsx(data):
    """جدول Excel للوحة الفرز: ورقة لكل حلقة + ورقة ملخّص + الانتظار والمفصولين."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = 'ملخّص'
    ws.sheet_view.rightToLeft = True

    head_fill = PatternFill('solid', fgColor='B17F4A')
    head_font = Font(name='Calibri', bold=True, color='FFFFFF', size=11)
    thin = Side(style='thin', color='E8D5B7')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal='center', vertical='center')

    def style_header(sh, ncols):
        for col in range(1, ncols + 1):
            cell = sh.cell(row=1, column=col)
            cell.fill, cell.font, cell.alignment, cell.border = head_fill, head_font, center, border
        sh.freeze_panes = 'A2'
        sh.sheet_view.rightToLeft = True

    ws.append(['الحلقة', 'الأستاذ', 'عدد الطلاب'])
    style_header(ws, 3)
    circles = data.get('circles') or []
    for c in circles:
        ws.append([c.get('name') or '', c.get('teacher') or 'بلا أستاذ', c.get('count', 0)])
    if data.get('waiting'):
        ws.append(['قائمة الانتظار', '—', len(data['waiting'])])
    if data.get('withdrawn'):
        ws.append(['المفصولون', '—', len(data['withdrawn'])])
    ws.append(['الإجمالي', '', data.get('total', 0)])
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=3):
        for cell in row:
            cell.border = border
            cell.alignment = Alignment(horizontal='right', vertical='center')
    ws.column_dimensions['A'].width = 30
    ws.column_dimensions['B'].width = 26
    ws.column_dimensions['C'].width = 13

    # ورقة لكل حلقة فيها طلاب
    used = set()
    for c in circles:
        if not c.get('students'):
            continue
        name = (c.get('name') or 'حلقة')[:28]
        base, i = name, 2
        while name in used:
            name = f'{base[:26]} ({i})'
            i += 1
        used.add(name)
        sh = wb.create_sheet(name)
        sh.append(['م', 'اسم الطالب', 'آخر صفحة', 'سنة الميلاد', 'الحالة'])
        style_header(sh, 5)
        for idx, s in enumerate(c['students'], 1):
            sh.append([idx, s.get('name') or '', s.get('page') or '', s.get('birth_year') or '',
                       s.get('state') or ''])
        for row in sh.iter_rows(min_row=2, max_row=sh.max_row, max_col=5):
            for cell in row:
                cell.border = border
                cell.alignment = Alignment(horizontal='right', vertical='center')
        for col, w in zip('ABCDE', (6, 32, 12, 13, 18)):
            sh.column_dimensions[col].width = w

    for key, title, cols in (
        ('waiting', 'قائمة الانتظار', ['م', 'اسم الطالب', 'في الانتظار منذ', 'الهاتف', 'ملاحظات']),
        ('withdrawn', 'المفصولون', ['م', 'اسم الطالب', 'تاريخ الفصل', 'سجلات الحضور']),
    ):
        items = data.get(key) or []
        if not items:
            continue
        sh = wb.create_sheet(title)
        sh.append(cols)
        style_header(sh, len(cols))
        for idx, s in enumerate(items, 1):
            if key == 'waiting':
                sh.append([idx, s.get('name') or '', s.get('since') or '', s.get('phone') or '',
                           s.get('notes') or ''])
            else:
                sh.append([idx, s.get('name') or '', s.get('since') or '', s.get('attendance', '')])
        for row in sh.iter_rows(min_row=2, max_row=sh.max_row, max_col=len(cols)):
            for cell in row:
                cell.border = border
                cell.alignment = Alignment(horizontal='right', vertical='center')
        for i, w in enumerate((6, 30, 16, 16, 30)[:len(cols)]):
            sh.column_dimensions[get_column_letter(i + 1)].width = w

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()

def build_sort_table_pdf(data):
    """
    **جدول واحد مصفوف** لكل الحلقات (لا بطاقة لكل حلقة):
      اسم الحلقة | اسم الأستاذ | الطلاب (بترتيبهم)
    كل حلقة صفٌّ واحد، والطلاب في خليّة واحدة مرقّمة (1. اسم، 2. اسم …).
    """
    _register_fonts()
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(PAGE_W / 2, 22, ar(f'صفحة {doc.page}'))
        canvas.drawRightString(PAGE_W - MARGIN, 22, ar('مسجد طه — جدول الحلقات'))
        canvas.setStrokeColor(LINE)
        canvas.line(MARGIN, 34, PAGE_W - MARGIN, 34)
        canvas.restoreState()

    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=MARGIN, bottomMargin=48,
                          title='جدول الحلقات — مسجد طه', author='مسجد طه')
    doc.addPageTemplates([PageTemplate(
        id='main', onPage=footer,
        frames=[Frame(MARGIN, 48, CONTENT_W, PAGE_H - MARGIN - 48, id='f',
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)],
    )])

    day = data.get('date') or timezone.localdate()
    story = [_banner('جدول الحلقات — كامل الحلقات'), Spacer(1, 8),
             _line(f'التاريخ: {day.isoformat()}   ·   الحلقات: {len(data.get("circles") or [])}'
                   f'   ·   الطلاب: {data.get("total", 0)}', size=9.5),
             Spacer(1, 10)]

    cell_style = ParagraphStyle('cell', fontName=FONT, fontSize=8.6, leading=13,
                                alignment=TA_RIGHT, textColor=INK)
    head_style = ParagraphStyle('ch', fontName=FONT_BOLD, fontSize=9.5, leading=13,
                                alignment=TA_RIGHT, textColor=colors.white)

    def names_cell(students):
        if not students:
            return Paragraph(ar('—'), cell_style)
        lines = []
        for i, s in enumerate(students, 1):
            page = f' <font size=7 color="#8a7862">ص {s["page"]}</font>' if s.get('page') else ''
            lines.append(f'{i}. {s.get("name") or ""}{page}')
        return Paragraph('<br/>'.join(ar(x) for x in lines), cell_style)

    widths = [118, 118, CONTENT_W - 236]
    rows = [[Paragraph(ar(h), head_style) for h in ('اسم الحلقة', 'اسم الأستاذ', 'الطلاب بالترتيب')]]
    for c in (data.get('circles') or []):
        rows.append([
            Paragraph(ar(c.get('name') or ''), cell_style),
            Paragraph(ar(c.get('teacher') or 'بلا أستاذ'), cell_style),
            names_cell(c.get('students') or []),
        ])
    if len(rows) == 1:
        story.append(_line('لا توجد حلقات.'))
    else:
        t = Table(rows, colWidths=widths[::-1], repeatRows=1)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), GOLD),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.4, LINE),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, SOFT]),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(t)

    doc.build(story)
    return buf.getvalue()


def sort_table_xlsx(data):
    """جدول Excel واحد مصفوف: اسم الحلقة | اسم الأستاذ | عدد الطلاب | الطلاب بالترتيب."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

    wb = Workbook()
    ws = wb.active
    ws.title = 'جدول الحلقات'
    ws.sheet_view.rightToLeft = True

    head_fill = PatternFill('solid', fgColor='B17F4A')
    head_font = Font(bold=True, color='FFFFFF', size=11)
    thin = Side(style='thin', color='E8D5B7')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    right = Alignment(horizontal='right', vertical='top', wrap_text=True)

    ws.append(['م', 'اسم الحلقة', 'اسم الأستاذ', 'عدد الطلاب', 'الطلاب بالترتيب'])
    for cell in ws[1]:
        cell.fill, cell.font, cell.alignment, cell.border = head_fill, head_font, center, border
    ws.freeze_panes = 'A2'

    circles = data.get('circles') or []
    for i, c in enumerate(circles, 1):
        students = c.get('students') or []
        names = '\n'.join(f'{n}. {s.get("name") or ""}' for n, s in enumerate(students, 1))
        ws.append([i, c.get('name') or '', c.get('teacher') or 'بلا أستاذ', len(students), names])

    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=5):
        for cell in row:
            cell.border = border
            cell.alignment = right if cell.column == 5 else Alignment(
                horizontal='right', vertical='center')
    for col, w in zip('ABCDE', (6, 26, 24, 11, 60)):
        ws.column_dimensions[col].width = w
    # ارتفاع صفّي حسب عدد الطلاب حتى لا تنضغط الأسماء
    for i, c in enumerate(circles, 2):
        n = max(1, len(c.get('students') or []))
        ws.row_dimensions[i].height = min(15 * n, 320)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
