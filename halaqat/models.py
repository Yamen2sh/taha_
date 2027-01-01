import datetime

from django.conf import settings
from django.db import models
from django.utils import timezone


def age_from_birth_date(birth_date, on=None):
    on = on or timezone.localdate()
    return on.year - birth_date.year - ((on.month, on.day) < (birth_date.month, birth_date.day))


# قرابة صاحب الرقم بالطالب: قائمة مغلقة تُعرض منسدلةً. الصفات القديمة المخزّنة تبقى كما هي
# إلى أن يغيّرها المستخدم.
PHONE_RELATIONS = ('والد', 'والدة', 'أخ', 'أخت', 'جد', 'عم', 'خال')
PHONE_RELATION_ERROR = 'اختر صلة القرابة من القائمة: ' + '، '.join(PHONE_RELATIONS)


def relation_allowed(label, current=''):
    """فارغة، أو من القائمة، أو الصفة القديمة نفسها دون تغيير."""
    return label in ('', current) or label in PHONE_RELATIONS


class Teacher(models.Model):
    """المعلم المسؤول عن حلقة أو أكثر"""
    name = models.CharField('اسم الأستاذ', max_length=150)
    phone = models.CharField('رقم الهاتف', max_length=20, blank=True)

    class Meta:
        verbose_name = 'أستاذ'
        verbose_name_plural = 'الأساتذة'
        ordering = ['name']

    def __str__(self):
        return self.name

    @classmethod
    def get_or_create_by_name(cls, name):
        """
        الأستاذ بهذا الاسم (الأقدم إن تكرر) أو ينشئه. الاسم غير فريد في النظام عمداً،
        فلا نستعمل get_or_create لأنه يرفع MultipleObjectsReturned عند تكرار الاسم.
        """
        name = (name or '').strip()[:150]
        return cls.objects.filter(name=name).order_by('id').first() or cls.objects.create(name=name)


class Circle(models.Model):
    """حلقة قرآنية"""
    name = models.CharField('اسم الحلقة', max_length=150)
    teacher = models.ForeignKey(
        Teacher, verbose_name='الأستاذ المسؤول',
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name='circles',
    )
    description = models.CharField('وصف مختصر', max_length=255, blank=True)
    whatsapp_group_invite = models.URLField('رابط مجموعة واتساب الحلقة', blank=True, default='', max_length=255)
    display_order = models.PositiveIntegerField('ترتيب العرض', default=0, help_text='كلما كان الرقم أصغر ظهرت الحلقة أولاً في قائمة الحلقات.')
    # ربط مؤقت: أستاذ آخر يتولى الحلقة في يوم محدد فقط، ثم ترجع الحلقة لأستاذها الأساسي تلقائياً.
    substitute_teacher = models.ForeignKey(
        Teacher, verbose_name='أستاذ بديل (يوم الربط فقط)',
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name='substitute_circles',
    )
    substitute_date = models.DateField('يوم الربط المؤقت', null=True, blank=True)
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)

    class Meta:
        verbose_name = 'حلقة'
        verbose_name_plural = 'الحلقات'
        ordering = ['display_order', 'name', 'id']

    def __str__(self):
        return self.name

    @property
    def student_count(self):
        """عدد المسنَدين فعلاً: لا مفصول ولا موقوف في الحاوية (نفس تعريف الحضور)."""
        return self.students.filter(parked_at__isnull=True, withdrawn_at__isnull=True).count()

    def teacher_on(self, date):
        """
        الأستاذ الذي تُسجَّل الحلقة باسمه: **الأساسي دائماً**. الربط المؤقت لا يستبدله،
        بل يتيح الحلقة لحساب الأستاذ البديل يوم الربط (راجع `is_substituted_on`).
        """
        return self.teacher

    def is_substituted_on(self, date):
        return bool(self.substitute_teacher_id and self.substitute_date and date and self.substitute_date == date)

    def current_students(self):
        """
        الطلاب **الموجودون فعلاً في الحلقة الآن**: لا مفصول، لا موقوف في الحاوية،
        ولا من في قائمة الانتظار (المنتظر بلا حلقة أصلاً، وهذا احتياط لسجل قديم
        يحمل حلقةً مع waiting_since بلا فصل).

        هذا هو التعريف الوحيد المعتمد في كل الصفحات والإحصائيات والتصدير — فالفصل لا
        يحذف السجل لكنه يُخرج الطالب من كل عدد ومن كل قائمة ومن كل نسبة.
        """
        return self.students.filter(withdrawn_at__isnull=True, parked_at__isnull=True,
                                    waiting_since__isnull=True)

    def current_student_count(self):
        return self.current_students().count()

    def session_days(self, start=None, end=None):
        """
        أيام الدوام الفعلية للحلقة = أي يوم سُجّل فيه حضور لطالب **من طلابها الحاليين**.
        لا تعتمد على حلقة السجل (لم يبقَ للسجل حلقة)، فالحلقة لا تتلوّث بأيام حلقة أخرى،
        والطالب المنتقل يأخذ أيامه التاريخية معه إلى حلقته الجديدة.
        """
        qs = Attendance.objects.filter(student__circle=self, student__withdrawn_at__isnull=True)
        if start:
            qs = qs.filter(date__gte=start)
        if end:
            qs = qs.filter(date__lte=end)
        return set(qs.values_list('date', flat=True).distinct())

    def attendance_rate(self, days=30):
        """نسبة الحضور خلال آخر عدد أيام محدد (احتساب: (حاضر+تأخر) / (حاضر+تأخر+غائب))"""
        since = timezone.localdate() - datetime.timedelta(days=days)
        qs = Attendance.objects.filter(student__circle=self, date__gte=since)
        total = qs.exclude(status='excused').count()
        if total == 0:
            return None
        present = qs.filter(status__in=['present', 'late']).count()
        return round((present / total) * 100)

    def attendance_progress(self, date):
        """هل تم تسجيل حضور الجميع (كل الطلاب + الأستاذ) في هذا التاريخ؟ يُستخدم لتلوين كرت الحلقة."""
        total = self.current_student_count()
        recorded = Attendance.objects.filter(student__circle=self, date=date).count()
        if self.teacher:
            total += 1
            if TeacherAttendance.objects.filter(teacher=self.teacher, circle=self, date=date).exists():
                recorded += 1
        return {'total': total, 'recorded': recorded, 'complete': total > 0 and recorded >= total}


class WhatsAppGroupSettings(models.Model):
    """رابط المجموعة العامة، إعداد واحد لكامل المسجد."""
    general_invite = models.URLField('رابط مجموعة واتساب العامة', blank=True, default='', max_length=255)

    class Meta:
        verbose_name = 'إعداد مجموعة واتساب العامة'
        verbose_name_plural = 'إعداد مجموعة واتساب العامة'


class StudentQuerySet(models.QuerySet):
    """استعلامات الطلاب مع تمييز المفصولين عن النشطين."""

    def active(self):
        """الطلاب النشطون فقط (غير مفصولين) — الافتراضي في لوحات الحضور والتسميع."""
        return self.filter(withdrawn_at__isnull=True)

    def withdrawn(self):
        """الطلاب المفصولون فقط — تظهر لإعادتهم عند عودتهم."""
        return self.filter(withdrawn_at__isnull=False)

    def waiting(self):
        """قائمة الانتظار: مسجَّلون بلا حلقة ولم يُفصلوا — لا حضور ولا غياب لهم."""
        return self.filter(withdrawn_at__isnull=True, circle__isnull=True, parked_at__isnull=True)

    def in_circles(self):
        """الطلاب الموزَّعون فعلاً على حلقات (لا مفصولون، لا منتظرون، لا موقوفون)."""
        return self.filter(withdrawn_at__isnull=True, circle__isnull=False,
                           parked_at__isnull=True)


class Student(models.Model):
    """طالب داخل حلقة — سجله لا يُحذف، بل يُفصل ثم يُعاد."""
    name = models.CharField('اسم الطالب', max_length=150)
    phone = models.CharField('رقم الهاتف', max_length=20, blank=True)
    # رقمان احتياطيان لولي الأمر: يُجرَّب الأول ثم الثاني فالثالث عند إرسال واتساب.
    phone_alt1 = models.CharField('رقم احتياطي ١', max_length=20, blank=True, default='')
    phone_alt2 = models.CharField('رقم احتياطي ٢', max_length=20, blank=True, default='')
    # صفة كل رقم: من هو صاحبه (الأب، الأم، الطالب نفسه، الجد…). حرّة النص لأن العائلات
    # تختلف، ويُقترح أشهر الصفات في الواجهة. تُعرَض بجانب الرقم في كل صفحة ومراسلة،
    # وتُصدَّر مع الأرقام إلى Excel حتى لا يضيع معنى الرقم عند النقل بين الأنظمة.
    phone_label = models.CharField('صفة الرقم الأساسي', max_length=40, blank=True, default='')
    phone_alt1_label = models.CharField('صفة احتياطي ١', max_length=40, blank=True, default='')
    phone_alt2_label = models.CharField('صفة احتياطي ٢', max_length=40, blank=True, default='')
    # مفاتيح الخانات مرتّبة حسب أولوية واتساب، والفارغ يحافظ على ترتيب الأرقام القديمة.
    phone_order = models.JSONField('ترتيب أرقام التواصل', default=list, blank=True)
    circle = models.ForeignKey(
        Circle, verbose_name='الحلقة',
        # SET_NULL (لا CASCADE): حذف حلقة يجب ألّا يمحو سجلات طلابها — يصبحون «بلا حلقة»
        # فيبقى حضورهم وتسميعهم محفوظاً، ويمكن إعادتهم إلى حلقة لاحقاً.
        on_delete=models.SET_NULL, null=True, blank=True, related_name='students',
    )
    notes = models.CharField('ملاحظات', max_length=255, blank=True)
    # تاريخ الميلاد يُدخَل **بالسنة فقط** (لا يوم ولا شهر). يحتفظ الحقل بصيغة تاريخ
    # (1 يناير من السنة) للتوافق مع بقية النظام والإحصاءات، والواجهة تعرض السنة وحدها.
    birth_date = models.DateField('سنة الميلاد', null=True, blank=True,
                                  help_text='السنة فقط — لا يُطلب اليوم ولا الشهر.')
    # الحاوية المؤقتة في لوحة الفرز: الطالب يبقى في حلقته في قاعدة البيانات لكنه يُخفى
    # من صفحات الحضور/التسميع حتى يُسحب إلى حلقة أخرى (parked_at = وقت الوضع).
    parked_at = models.DateTimeField('موضوع في الحاوية المؤقتة', null=True, blank=True)
    # قائمة الانتظار: مسجَّل بكل بياناته لكنه لم ينضم لحلقة بعد — لا سجلات حضور ولا غياب،
    # ولا يظهر مع الحلقات. يُسحب إلى حلقة من لوحة الفرز (أو يُفصل).
    waiting_since = models.DateTimeField('في قائمة الانتظار منذ', null=True, blank=True)
    # الفصل: لا يُحذف سجل الطالب أبداً — يُختم بالتاريخ ويختفي من لوحات الحضور والتسميع،
    # مع بقاء حضوره وتسميعه السابق. «إعادته» = مسح هذا الختم وإسناد حلقة له.
    withdrawn_at = models.DateTimeField('تاريخ الفصل', null=True, blank=True)
    withdrawn_reason = models.CharField('سبب الفصل', max_length=200, blank=True)
    joined_at = models.DateTimeField('تاريخ الانضمام', auto_now_add=True)
    updated_at = models.DateTimeField('آخر تعديل', auto_now=True, null=True)

    objects = StudentQuerySet.as_manager()

    class Meta:
        verbose_name = 'طالب'
        verbose_name_plural = 'الطلاب'
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # إسناد منتظر إلى حلقة (أو إعادته/إخراجه من الحاوية) يُسقط وسم الانتظار، وإلا اختفى من الحضور
        if self.pk and self.circle_id and self.waiting_since and not self.withdrawn_at and (
                Student.objects.filter(pk=self.pk)
                .exclude(circle_id=self.circle_id, withdrawn_at__isnull=True, parked_at__isnull=True)
                .exists()):
            self.waiting_since = None
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'waiting_since'})
        super().save(*args, **kwargs)

    def withdraw(self, reason=''):
        """فصل الطالب: يبقى السجل والسجلات، ويخرج من الحلقات والحضور."""
        self.withdrawn_at = timezone.now()
        self.withdrawn_reason = (reason or '').strip()[:200]
        self.parked_at = None
        self.save(update_fields=['withdrawn_at', 'withdrawn_reason', 'parked_at', 'updated_at'])

    def reinstate(self, circle=None):
        """إعادة طالب مفصول: يُمسح ختم الفصل ويُسند إلى حلقة (اختياري)."""
        self.withdrawn_at = None
        self.withdrawn_reason = ''
        self.parked_at = None
        if circle is not None:
            self.circle = circle
        self.save(update_fields=['withdrawn_at', 'withdrawn_reason', 'parked_at', 'circle', 'updated_at'])

    @property
    def age(self):
        """العمر بالسنوات الكاملة من سنة الميلاد (None إن لم تُحدَّد)."""
        if not self.birth_date:
            return None
        return age_from_birth_date(self.birth_date)

    def phones(self):
        """أرقام التواصل بترتيب الأولوية، بلا فراغات أو تكرار للإرسال."""
        result = []
        for entry in self.phone_entries():
            if entry['number'] not in result:
                result.append(entry['number'])
        return result

    def phone_entries(self):
        """الخانات القديمة والأرقام الإضافية بترتيب المستخدم، دون تخمين صفاتها."""
        from .whatsapp_utils import display_phone, wa_number
        pairs = [
            ('primary', self.phone_label, self.phone),
            ('alt1', self.phone_alt1_label, self.phone_alt1),
            ('alt2', self.phone_alt2_label, self.phone_alt2),
        ]
        if self.pk:
            pairs.extend((f'extra:{p.pk}', p.label, p.number) for p in self.extra_phones.all())
        values = {}
        for key, label, raw in pairs:
            number = (raw or '').strip()
            if number and number not in ('-', '—'):
                values[key] = {'key': key, 'label': (label or '').strip(), 'number': number,
                               'display': display_phone(number) or number, 'wa': wa_number(number)}
        order = self.phone_order if isinstance(self.phone_order, list) else []
        keys = []
        for key in list(order) + list(values):
            if isinstance(key, str) and key in values and key not in keys:
                keys.append(key)
        entries = []
        for position, key in enumerate(keys, 1):
            entries.append({**values[key], 'order': position})
        return entries

    @property
    def is_parked(self):
        """هل الطالب موضوع مؤقتاً في الحاوية الفارغة بلوحة الفرز؟"""
        return self.parked_at is not None

    @property
    def is_withdrawn(self):
        """هل الطالب مفصول (سجله محفوظ، لكنه خارج الحلقات والحضور)؟"""
        return self.withdrawn_at is not None

    @property
    def is_waiting(self):
        """هل هو في قائمة الانتظار (مسجَّل، بلا حلقة، لم تُسجَّل له حضور ولا غياب)؟"""
        return (self.withdrawn_at is None and self.circle_id is None
                and self.parked_at is None)

    def join_circle(self, circle):
        """من قائمة الانتظار إلى حلقة: تبدأ سجلات الحضور من يوم الانضمام."""
        self.circle = circle
        self.parked_at = None
        self.waiting_since = None
        self.save(update_fields=['circle', 'parked_at', 'waiting_since', 'updated_at'])

    @property
    def birth_year(self):
        return self.birth_date.year if self.birth_date else None

    @staticmethod
    def date_from_year(year):
        """سنة الميلاد → تاريخ (1 يناير) — التخزين يبقى تاريخاً، والعرض بالسنة وحدها."""
        try:
            return datetime.date(int(year), 1, 1)
        except (TypeError, ValueError):
            return None

    def last_recitation(self):
        # «المُسرَد له» لم يسمّع شيئاً بنفسه: سجله للعرض فقط ولا يدخل في تقدّمه (آخر صفحة/آخر تسميع)
        return self.recitations.exclude(partner_role='listener').order_by('-date', '-id').first()

    @property
    def last_recited_page(self):
        """رقم آخر صفحة سمّعها الطالب (None إن لم يسمّع بعد) — يظهر كوسم جانب اسمه."""
        last = self.last_recitation()
        if not last:
            return None
        from .quran import page_of
        try:
            return last.to_page or page_of(last.to_surah, last.to_ayah)
        except Exception:
            return None

    @property
    def last_recited_on(self):
        last = self.last_recitation()
        return last.date if last else None

    def attendance_rate(self, days=90):
        since = timezone.localdate() - datetime.timedelta(days=days)
        qs = Attendance.objects.filter(student=self, date__gte=since)
        total = qs.exclude(status='excused').count()
        if total == 0:
            return None
        present = qs.filter(status__in=['present', 'late']).count()
        return round((present / total) * 100)

    def absence_count(self, days, before_date=None):
        """عدد أيام الغياب خلال آخر (days) يوماً، محسوبة قبل تاريخ محدد (افتراضياً اليوم)."""
        before_date = before_date or timezone.localdate()
        since = before_date - datetime.timedelta(days=days - 1)
        return Attendance.objects.filter(
            student=self, status='absent', date__gte=since, date__lte=before_date,
        ).count()


class StudentExtraPhone(models.Model):
    """رقم إضافي؛ الخانات الثلاث السابقة تبقى كما هي للتوافق مع الاستيراد القديم."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='extra_phones')
    number = models.CharField('رقم الهاتف', max_length=20)
    label = models.CharField('صفة صاحب الرقم', max_length=40, blank=True, default='')

    class Meta:
        ordering = ['id']
        verbose_name = 'رقم طالب إضافي'
        verbose_name_plural = 'أرقام الطلاب الإضافية'


class Attendance(models.Model):
    """
    سجل حضور يومي لطالب — **مرتبط بالطالب وحده، بلا حلقة**.

    لماذا بلا حلقة؟ لأن الحلقة صفة متغيّرة في حياة الطالب، لا صفة ثابتة في السجل.
    حين كان السجل يحمل حلقة، كان نقل الطالب بين الحلقات يُبقي سجلاته القديمة على
    الحلقة السابقة، فتنقسم أرقامه بين حلقتين وتختلّ الإحصاءات ومؤشرات اكتمال الحضور.
    الآن: الحلقة تُقرأ دائماً من `student.circle` الحالية، والحضور يتبع الطالب أينما انتقل.
    أيام دوام الحلقة تُشتق من حضور طلابها الحاليين (`Circle.session_days`).
    """

    STATUS_CHOICES = [
        ('present', 'حاضر'),
        ('late', 'تأخر'),
        ('excused', 'إذن'),
        ('absent', 'غائب'),
    ]

    student = models.ForeignKey(
        Student, verbose_name='الطالب',
        on_delete=models.CASCADE, related_name='attendance_records',
    )
    date = models.DateField('التاريخ', default=timezone.now)
    status = models.CharField('الحالة', max_length=10, choices=STATUS_CHOICES, default='present')
    recorded_at = models.DateTimeField('وقت التسجيل', auto_now=True)

    class Meta:
        verbose_name = 'سجل حضور'
        verbose_name_plural = 'سجلات الحضور'
        # طالب واحد لا يمكن أن يملك أكثر من سجل حضور في نفس اليوم
        unique_together = [('student', 'date')]
        ordering = ['-date']
        indexes = [models.Index(fields=['date', 'status'], name='att_date_status_idx')]

    def __str__(self):
        return f'{self.student.name} - {self.date} - {self.get_status_display()}'


class TeacherAttendance(models.Model):
    """سجل حضور يومي للأستاذ المسؤول عن حلقة - بنفس منطق حضور الطلاب"""

    STATUS_CHOICES = Attendance.STATUS_CHOICES

    teacher = models.ForeignKey(
        Teacher, verbose_name='الأستاذ',
        on_delete=models.CASCADE, related_name='attendance_records',
    )
    circle = models.ForeignKey(
        Circle, verbose_name='الحلقة',
        on_delete=models.SET_NULL, null=True, blank=True, related_name='teacher_attendance_records',
    )
    date = models.DateField('التاريخ', default=timezone.now)
    status = models.CharField('الحالة', max_length=10, choices=STATUS_CHOICES, default='present')
    recorded_at = models.DateTimeField('وقت التسجيل', auto_now=True)

    class Meta:
        verbose_name = 'حضور أستاذ'
        verbose_name_plural = 'حضور الأساتذة'
        # الأستاذ لا يمكن أن يملك أكثر من سجل حضور لنفس الحلقة في نفس اليوم
        unique_together = [('teacher', 'circle', 'date')]
        ordering = ['-date']
        indexes = [models.Index(fields=['date'], name='tatt_date_idx')]

    def __str__(self):
        return f'{self.teacher.name} - {self.circle.name if self.circle else "حلقة محذوفة"} - {self.date} - {self.get_status_display()}'


class Course(models.Model):
    """دورة أو درس إضافي لفئة محددة من الطلاب (مستقل عن الحلقات الأساسية). يمكن أن يكون للدورة أكثر من أستاذ."""
    name = models.CharField('اسم الدورة / الدرس', max_length=150)
    teachers = models.ManyToManyField(
        Teacher, verbose_name='الأساتذة / المحاضرون المسؤولون',
        related_name='courses', blank=True,
    )
    description = models.CharField('وصف مختصر', max_length=255, blank=True)
    students = models.ManyToManyField(
        Student, verbose_name='الطلاب المشاركون',
        related_name='courses', blank=True,
    )
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)

    class Meta:
        verbose_name = 'دورة / درس إضافي'
        verbose_name_plural = 'الدورات والدروس الإضافية'
        ordering = ['name']

    def __str__(self):
        return self.name

    def current_students(self):
        """الطلاب الموجودون فعلاً في الدورة: لا مفصول، لا موقوف، لا منتظر."""
        return self.students.filter(withdrawn_at__isnull=True, parked_at__isnull=True,
                                    waiting_since__isnull=True)

    def current_student_count(self):
        return self.current_students().count()

    @property
    def student_count(self):
        """عدد الموجودين فعلاً (المفصول والموقوف مستبعَدون من كل عدد)."""
        return self.current_students().count()

    def attendance_rate(self, days=30):
        since = timezone.localdate() - datetime.timedelta(days=days)
        qs = CourseAttendance.objects.filter(course=self, date__gte=since)
        total = qs.exclude(status='excused').count()
        if total == 0:
            return None
        present = qs.filter(status__in=['present', 'late']).count()
        return round((present / total) * 100)

    def attendance_progress(self, date):
        """هل تم تسجيل حضور جميع المشاركين الموجودين (+الأساتذة إن وُجدوا) في هذا التاريخ؟"""
        total = self.current_student_count()
        recorded = CourseAttendance.objects.filter(course=self, date=date).count()
        teacher_count = self.teachers.count()
        total += teacher_count
        if teacher_count:
            recorded += CourseTeacherAttendance.objects.filter(
                course=self, date=date, teacher__in=self.teachers.all()
            ).count()
        return {'total': total, 'recorded': recorded, 'complete': total > 0 and recorded >= total}


class CourseAttendance(models.Model):
    """سجل حضور يومي لطالب مشارك في دورة/درس إضافي - مستقل عن حضور الحلقة الأساسية"""

    STATUS_CHOICES = Attendance.STATUS_CHOICES

    student = models.ForeignKey(
        Student, verbose_name='الطالب',
        on_delete=models.CASCADE, related_name='course_attendance_records',
    )
    course = models.ForeignKey(
        Course, verbose_name='الدورة / الدرس',
        on_delete=models.CASCADE, related_name='attendance_records',
    )
    date = models.DateField('التاريخ', default=timezone.now)
    status = models.CharField('الحالة', max_length=10, choices=STATUS_CHOICES, default='present')
    recorded_at = models.DateTimeField('وقت التسجيل', auto_now=True)

    class Meta:
        verbose_name = 'حضور دورة'
        verbose_name_plural = 'سجلات حضور الدورات'
        unique_together = [('student', 'course', 'date')]
        ordering = ['-date']

    def __str__(self):
        return f'{self.student.name} - {self.course.name} - {self.date} - {self.get_status_display()}'


class CourseTeacherAttendance(models.Model):
    """سجل حضور يومي لأستاذ/محاضر دورة أو درس إضافي"""

    STATUS_CHOICES = Attendance.STATUS_CHOICES

    teacher = models.ForeignKey(
        Teacher, verbose_name='الأستاذ',
        on_delete=models.CASCADE, related_name='course_attendance_records',
    )
    course = models.ForeignKey(
        Course, verbose_name='الدورة / الدرس',
        on_delete=models.CASCADE, related_name='teacher_attendance_records',
    )
    date = models.DateField('التاريخ', default=timezone.now)
    status = models.CharField('الحالة', max_length=10, choices=STATUS_CHOICES, default='present')
    recorded_at = models.DateTimeField('وقت التسجيل', auto_now=True)

    class Meta:
        verbose_name = 'حضور أستاذ دورة'
        verbose_name_plural = 'حضور أساتذة الدورات'
        unique_together = [('teacher', 'course', 'date')]
        ordering = ['-date']

    def __str__(self):
        return f'{self.teacher.name} - {self.course.name} - {self.date} - {self.get_status_display()}'

class TeacherDailyAttendance(models.Model):
    """
    تفقّد عام يومي للأستاذ، مستقل عن أي حلقة أو دورة محددة.
    يُستخدم في صفحة "الأساتذة" لتسجيل حضور من لم يُؤخذ له تفقد ضمن حلقة/دورة اليوم
    (خصوصاً الأساتذة غير المرتبطين بأي حلقة).
    """

    STATUS_CHOICES = Attendance.STATUS_CHOICES

    teacher = models.ForeignKey(
        Teacher, verbose_name='الأستاذ',
        on_delete=models.CASCADE, related_name='general_attendance_records',
    )
    date = models.DateField('التاريخ', default=timezone.now)
    status = models.CharField('الحالة', max_length=10, choices=STATUS_CHOICES, default='present')
    recorded_at = models.DateTimeField('وقت التسجيل', auto_now=True)

    class Meta:
        verbose_name = 'تفقد عام لأستاذ'
        verbose_name_plural = 'التفقد العام للأساتذة'
        unique_together = [('teacher', 'date')]
        ordering = ['-date']

    def __str__(self):
        return f'{self.teacher.name} - {self.date} - {self.get_status_display()}'


class Sabr(models.Model):
    """سبر (اختبار) يجريه الطالب — يُسجَّل بتاريخ اليوم افتراضياً ويمكن تغيير التاريخ."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='sabrs', verbose_name='الطالب')
    date = models.DateField('تاريخ السبر', default=timezone.localdate)
    notes = models.TextField('تفاصيل السبر والملاحظات', blank=True, default='')
    created_at = models.DateTimeField('وقت التسجيل', auto_now_add=True)

    class Meta:
        verbose_name = 'سبر'
        verbose_name_plural = 'السبر'
        ordering = ['-date', '-id']

    def __str__(self):
        return f'{self.student.name} — {self.date}'


class Recitation(models.Model):
    """
    تسميع: ما سمّعه الطالب من القرآن الكريم بتاريخ محدد.

    طريقتان:
      • pages — «بالصفحات»: من صفحة … إلى صفحة (افتراضياً صفحة واحدة)، ويُشتق منها نطاق الآيات.
      • surah — «بأسماء السور» (آخر جزأين: الملك ← الناس): يُختار اسم السورة ثم صفحة/صفحات منها.
    تُحفظ الحلقة وقت التسميع، فلا يتغيّر سجل التسميع القديم إن انتقل الطالب لحلقة أخرى.
    """

    KIND_CHOICES = [
        ('new', 'حفظ جديد'),
        ('review', 'مراجعة'),
        # «قراءة على الحاضر»: يقرأ الطالب أمام الحاضرين ما سمّعه غيره، أو قراءة حرة —
        # ليست حفظاً جديداً ولا مراجعة، فلا تدخل في حساب الصفحات المسمّعة.
        ('reading', 'قراءة على الحاضر'),
    ]
    GRADE_CHOICES = [
        ('excellent', 'ممتاز'),
        ('very_good', 'جيد جداً'),
        ('good', 'جيد'),
        ('acceptable', 'مقبول'),
        ('repeat', 'يحتاج إعادة'),
    ]
    MODE_CHOICES = [
        ('pages', 'بالصفحات'),
        ('surah', 'بأسماء السور'),
    ]

    student = models.ForeignKey(
        Student, verbose_name='الطالب',
        on_delete=models.CASCADE, related_name='recitations',
    )
    # لا حقل «حلقة» هنا عمداً: التسميع يخصّ الطالب لا الحلقة، فحلقته تُقرأ من
    # student.circle الحالية — فلا يضيع تسميعه القديم عند نقله بين الحلقات.
    date = models.DateField('تاريخ التسميع', default=timezone.localdate)
    kind = models.CharField('النوع', max_length=10, choices=KIND_CHOICES, default='new')
    mode = models.CharField('طريقة التسميع', max_length=6, choices=MODE_CHOICES, default='pages')
    from_page = models.PositiveSmallIntegerField('من صفحة', null=True, blank=True)
    to_page = models.PositiveSmallIntegerField('إلى صفحة', null=True, blank=True)
    surah = models.PositiveSmallIntegerField('السورة (وضع السور)', null=True, blank=True)
    # نطاق الآيات — يُشتق تلقائياً من الصفحات، ويبقى محفوظاً للسجلات القديمة والتصدير
    from_surah = models.PositiveSmallIntegerField('من سورة', null=True, blank=True)
    from_ayah = models.PositiveSmallIntegerField('من آية', null=True, blank=True)
    to_surah = models.PositiveSmallIntegerField('إلى سورة', null=True, blank=True)
    to_ayah = models.PositiveSmallIntegerField('إلى آية', null=True, blank=True)
    grade = models.CharField('التقدير', max_length=12, choices=GRADE_CHOICES, blank=True, default='')
    # جزء من صفحة واحدة بالأرباع: 1 = ربع، 2 = نصف، 3 = ثلاثة أرباع (فارغ = صفحة كاملة). لصفحة واحدة فقط.
    fraction = models.PositiveSmallIntegerField('جزء الصفحة (بالأرباع)', null=True, blank=True)
    # «سرد مع طالب»: يسمّع الطالب سرداً بين يدَي طالب آخر — من أي حلقة، لا يُشترط أن يكونا
    # في حلقة واحدة. السرد يُسجَّل **للطالبين**: سجل لكل واحد، كلٌّ منهما يعرف رفيقه،
    # وله دورٌ (سارد/مُسرد له) وتقدير مستقل. يُحفظ الاسم وقت التسميع أيضاً (partner_name)
    # حتى يبقى السجل صحيحاً لو حُذف الطالب الآخر أو انتقل.
    partner = models.ForeignKey(
        Student, verbose_name='يسرد مع الطالب', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='sabq_recitations',
    )
    partner_name = models.CharField('اسم الطالب المشارك (وقت التسميع)', max_length=150, blank=True, default='')
    # دور صاحب هذا السجل في السرد: هو الذي يسرد (reciter) أو الذي يُسرد له (listener).
    partner_role = models.CharField(
        'الدور في السرد', max_length=10, blank=True, default='',
        choices=[('reciter', 'سارد'), ('listener', 'مُسرد له')],
    )
    # السجل النظير الذي أُنشئ للطالب الآخر في نفس عملية السرد (يجمع الشقّين معاً).
    pair_sibling = models.ForeignKey(
        'self', verbose_name='السجل النظير', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='pair_twins',
    )
    notes = models.CharField('ملاحظات', max_length=255, blank=True, default='')
    naqarat = models.PositiveSmallIntegerField('عدد النقرات', default=0)
    raddat = models.PositiveSmallIntegerField('عدد الردّات', default=0)
    created_at = models.DateTimeField('وقت التسجيل', auto_now_add=True)

    class Meta:
        verbose_name = 'تسميع'
        verbose_name_plural = 'التسميع'
        ordering = ['-date', '-id']
        indexes = [models.Index(fields=['date'], name='rec_date_idx'), models.Index(fields=['student', 'date'], name='rec_student_date_idx')]

    def __str__(self):
        return f'{self.student.name} — {self.range_display} — {self.date}'

    # ── اشتقاق نطاق الآيات من الصفحات ──────────────────────────
    def apply_pages(self):
        """يحوّل صفحة البداية/النهاية إلى (سورة، آية) حتى تبقى سجلات الآيات متوافقة."""
        from .quran import page_start, page_end, validate_range
        if not (self.from_page and self.to_page):
            return
        fs, fa = page_start(self.from_page)
        ts, ta = page_end(self.to_page)
        if validate_range(fs, fa, ts, ta):
            return
        self.from_surah, self.from_ayah, self.to_surah, self.to_ayah = fs, fa, ts, ta

    FRACTION_LABELS = {1: 'ربع صفحة', 2: 'نصف صفحة', 3: 'ثلاثة أرباع صفحة'}

    def save(self, *args, **kwargs):
        if self.from_page and not self.to_page:
            self.to_page = self.from_page
        if self.fraction and (self.fraction not in self.FRACTION_LABELS or self.from_page != self.to_page):
            self.fraction = None          # الكسر لا يصحّ إلا لصفحة واحدة
        if self.from_page and self.to_page:
            if self.to_page < self.from_page:
                self.from_page, self.to_page = self.to_page, self.from_page
            self.apply_pages()
        super().save(*args, **kwargs)

    # ── العرض ──────────────────────────────────────────────────
    @property
    def page_span(self):
        if self.from_page and self.to_page:
            return self.to_page - self.from_page + 1
        return 0

    @property
    def page_amount(self):
        """مقدار ما سُمِّع بالصفحات (قد يكون كسراً: 0.25 / 0.5 / 0.75)."""
        if self.fraction and self.fraction in self.FRACTION_LABELS and self.from_page == self.to_page:
            return self.fraction / 4
        return self.page_span

    @property
    def amount_display(self):
        if self.fraction in self.FRACTION_LABELS and self.from_page == self.to_page:
            return self.FRACTION_LABELS[self.fraction]
        return f'{self.page_span} صفحة' if self.page_span else ''

    @property
    def surah_name(self):
        from .quran import SURAH_NAME
        n = self.surah or self.from_surah
        return SURAH_NAME.get(n, '')

    @property
    def notes_display(self):
        """الملاحظات للعرض بعد إخفاء بصمة منع التكرار [uid:…]."""
        import re
        return re.sub(r'^\[uid:[^\]]*\]\s*', '', self.notes or '')

    @property
    def range_display(self):
        """نص مقروء للمقطع: «صفحة 5» / «صفحة 5–7» / «الملك: الأولى والثانية»."""
        from .quran import page_range_display, surah_pages_display
        if self.mode == 'surah' and self.surah and self.from_page:
            return surah_pages_display(self.surah, self.from_page, self.to_page or self.from_page)
        if self.from_page and self.to_page:
            text = page_range_display(self.from_page, self.to_page)
            return f'{text} ({self.FRACTION_LABELS[self.fraction]})' if self.fraction in self.FRACTION_LABELS and self.from_page == self.to_page else text
        from .quran import format_range
        return format_range(self.from_surah, self.from_ayah, self.to_surah, self.to_ayah)

    @property
    def ayah_count(self):
        from .quran import safe_ayah_span
        return safe_ayah_span(self.from_surah, self.from_ayah, self.to_surah, self.to_ayah)

    @property
    def last_page(self):
        """رقم آخر صفحة في هذا التسميع (يُستخدم لوسم «آخر صفحة مسمّعة»)."""
        if self.to_page:
            return self.to_page
        from .quran import page_of
        try:
            return page_of(self.to_surah, self.to_ayah)
        except Exception:
            return None



class TeacherAccount(models.Model):
    """
    ربط حساب دخول بأستاذ: حين يدخل الأستاذ بحسابه يرى **حلقاته هو فقط**.

    • المدير العام (superuser) غير مقيَّد بهذا الجدول: يرى كل الحلقات دائماً.
    • كل أستاذ يُربط بحساب واحد (OneToOne)؛ والحلقة قد تُربط بأكثر من حساب — لكن
      عملياً كل أستاذ يرى حلقاته من `Circle.teacher` و`Circle.substitute_teacher`
      تلقائياً، وهذا الجدول يضيف الربط الصريح عند الحاجة (أستاذ بحلقة ليست له).
    """

    user = models.OneToOneField(
        'auth.User', verbose_name='حساب الدخول',
        on_delete=models.CASCADE, related_name='teacher_account',
    )
    teacher = models.ForeignKey(
        Teacher, verbose_name='الأستاذ',
        on_delete=models.CASCADE, related_name='accounts',
    )
    # صلاحية إضافية يمنحها المدير العام: يضيف السبر ويعدّله لطلاب حلقاته (الاطلاع وحده هو الأصل)
    can_add_sabr = models.BooleanField('يستطيع إضافة السبر', default=False)
    created_at = models.DateTimeField('تاريخ الربط', auto_now_add=True)

    class Meta:
        verbose_name = 'ربط حساب أستاذ'
        verbose_name_plural = 'ربط حسابات الأساتذة'
        ordering = ['teacher__name']

    def __str__(self):
        return f'{self.user.get_username()} ← {self.teacher.name}'


class AssistantQuery(models.Model):
    """سجل أسئلة المساعد الإحصائي: من سأل، وما السؤال، وما المواصفة التي نُفِّذت (للمراجعة وإعادة التشغيل بلا تكلفة)."""

    VIA_CHOICES = [
        ('ai', 'سؤال بالذكاء الاصطناعي'),
        ('manual', 'تعديل يدوي'),
    ]

    user = models.CharField('المستخدم', max_length=150)
    question = models.CharField('السؤال', max_length=500, blank=True, default='')
    spec = models.TextField('المواصفة (JSON)', blank=True, default='')
    via = models.CharField('الطريقة', max_length=10, choices=VIA_CHOICES, default='ai')
    rows = models.PositiveIntegerField('عدد الصفوف', default=0)
    ok = models.BooleanField('نجح', default=True)
    error = models.CharField('الخطأ', max_length=255, blank=True, default='')
    created_at = models.DateTimeField('الوقت', auto_now_add=True)

    class Meta:
        verbose_name = 'سؤال للمساعد'
        verbose_name_plural = 'أسئلة المساعد الإحصائي'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.user}: {self.question or "(تعديل يدوي)"}'


class AISettings(models.Model):
    """
    إعدادات المساعد الإحصائي — **البرومت فقط** (صف واحد، يُحرَّر من «المطور ← 🤖 الذكاء الاصطناعي»).

    • prompt: نص البرومت (system prompt) المستخدم فعلياً — يُملأ تلقائياً بالنص الافتراضي
      المضمّن في ai_query.DEFAULT_SYSTEM_PROMPT أول مرة، ويمكن تعديله من الصفحة.

    ملاحظة أمنية/تشغيلية: **مفتاح الـ API وعنوانه واسم النموذج لا تُحفظ في قاعدة البيانات أبداً**،
    بل تُقرأ من متغيّرات البيئة فقط. المطلوب عملياً مفتاح واحد فقط:
      GEMINI_API_KEY (أو AI_API_KEY / GOOGLE_API_KEY) — والعنوان والنموذج لهما قيم Gemini افتراضية.
    """

    name = models.CharField('الاسم', max_length=20, default='default', unique=True)
    prompt = models.TextField('البرومت (system prompt)', blank=True, default='')
    updated_at = models.DateTimeField('آخر تعديل', auto_now=True)

    class Meta:
        verbose_name = 'إعدادات الذكاء الاصطناعي'
        verbose_name_plural = 'إعدادات الذكاء الاصطناعي'

    def __str__(self):
        return 'إعدادات الذكاء الاصطناعي'

    @classmethod
    def load(cls):
        """
        يعيد الصف الوحيد (وينشئه بالبرومت الافتراضي إن لم يكن موجوداً).
        **لا يرفع استثناءً أبداً**: إن لم يُطبَّق الترحيل بعد (جدول مفقود) أو تعذّر الوصول
        لقاعدة البيانات، يُعاد كائن غير محفوظ بالبرومت الافتراضي حتى تبقى الصفحات تعمل.
        """
        from .ai_query import DEFAULT_SYSTEM_PROMPT
        try:
            obj, created = cls.objects.get_or_create(name='default')
            if created or not obj.prompt:
                obj.prompt = DEFAULT_SYSTEM_PROMPT
                obj.save(update_fields=['prompt'])
            return obj
        except Exception:                       # noqa: BLE001 — جدول مفقود/قاعدة غير مهيّأة
            return cls(name='default', prompt=DEFAULT_SYSTEM_PROMPT)

    @classmethod
    def is_ready(cls):
        """هل جدول الإعدادات موجود في قاعدة البيانات؟ (لعرض تنبيه الترحيل في صفحة المطور)"""
        from .schema_guard import _table_exists
        return _table_exists(cls._meta.db_table)

    # ── القيم الفعّالة: من متغيّرات البيئة فقط (لا قاعدة بيانات) ──
    @staticmethod
    def effective_key():
        from django.conf import settings
        return getattr(settings, 'AI_API_KEY', '')

    @staticmethod
    def effective_base_url():
        from django.conf import settings
        return getattr(settings, 'AI_BASE_URL', '') or 'https://generativelanguage.googleapis.com/v1beta'

    @staticmethod
    def effective_model():
        from django.conf import settings
        return getattr(settings, 'AI_MODEL', '') or 'gemini-flash-latest'

    @staticmethod
    def env_status():
        """حالة متغيّرات البيئة (للعرض في صفحة المطور دون كشف المفتاح)."""
        import os
        from django.conf import settings
        key = getattr(settings, 'AI_API_KEY', '') or ''
        return {
            'has_key': bool(key),
            'key_hint': (key[:4] + '…' + key[-4:]) if len(key) > 12 else ('••••' if key else ''),
            'key_env': getattr(settings, 'AI_API_KEY_ENV', '') if key else '',   # المتغيّر الذي اعتُمد فعلاً
            'base_url': getattr(settings, 'AI_BASE_URL', '') or 'https://generativelanguage.googleapis.com/v1beta',
            'base_url_env': ('AI_BASE_URL' if os.environ.get('AI_BASE_URL')
                             else 'AI_API_URL' if os.environ.get('AI_API_URL') else '(افتراضي: Gemini)'),
            'model': getattr(settings, 'AI_MODEL', '') or 'gemini-flash-latest',
            'model_env': ('AI_MODEL' if os.environ.get('AI_MODEL')
                          else 'AI_API_URL' if (os.environ.get('AI_API_URL') and '/models/' in os.environ.get('AI_API_URL', ''))
                          else '(افتراضي: Gemini)'),
        }

    def prompt_for(self, today, circle_names, weekday):
        """البرومت النهائي بعد تعبئة التاريخ وأسماء الحلقات."""
        from .ai_query import SYSTEM_PROMPT, _render_prompt, is_stock_prompt
        # البرومت غير المعدَّل (الافتراضي أو نسخته القديمة المخزّنة) ⇒ نستعمل الافتراضي الحالي دائماً؛
        # وأي برومت خصّصه المطوّر يُحترم، ويُلحَق به فهرس الحقول تلقائياً إن لم يذكر {fields}.
        template = SYSTEM_PROMPT if is_stock_prompt(self.prompt) else self.prompt
        return _render_prompt(template, today, circle_names)


class StudentNote(models.Model):
    """ملاحظة مؤرخة؛ المنشئ ثابت لضبط صلاحية الأستاذ، والمحرر يتغير عند التعديل."""
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='followup_notes', verbose_name='الطالب')
    text = models.TextField('نص الملاحظة', max_length=4000)
    created_at = models.DateTimeField('تاريخ الإضافة', auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField('آخر تعديل', auto_now=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='created_student_notes', verbose_name='الحساب المنشئ')
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='edited_student_notes', verbose_name='الحساب المحرر')
    creator_username = models.CharField('اسم الحساب المنشئ', max_length=150)
    editor_username = models.CharField('اسم الحساب المحرر', max_length=150)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = 'ملاحظة طالب'
        verbose_name_plural = 'ملاحظات الطلاب'

    def __str__(self):
        return f'{self.student} — {self.created_at}'
