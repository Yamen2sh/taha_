import datetime

from django import forms
from django.utils import timezone
from .models import (Teacher, Circle, Student, Course, PHONE_RELATIONS, PHONE_RELATION_ERROR,
                     relation_allowed)


class TeacherForm(forms.ModelForm):
    class Meta:
        model = Teacher
        fields = ['name', 'phone']
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'اسم الأستاذ الجديد'}),
            'phone': forms.TextInput(attrs={'placeholder': 'رقم الهاتف (اختياري)', 'dir': 'ltr'}),

        }


class CircleForm(forms.ModelForm):
    # حقل اختياري لإضافة أستاذ جديد مباشرة من نفس النموذج
    new_teacher_name = forms.CharField(
        label='أو أضف أستاذاً جديداً',
        max_length=150, required=False,
        widget=forms.TextInput(attrs={'placeholder': 'اسم الأستاذ الجديد (اختياري)'})
    )

    class Meta:
        model = Circle
        fields = ['name', 'teacher', 'description', 'display_order', 'whatsapp_group_invite']
        labels = {
            'name': 'اسم الحلقة',
            'teacher': 'الأستاذ المسؤول',
            'description': 'وصف مختصر',
            'display_order': 'ترتيب العرض',
        }
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'مثال: حلقة الأنعام'}),
            'description': forms.TextInput(attrs={'placeholder': 'وصف مختصر (اختياري)'}),
            'display_order': forms.NumberInput(attrs={'min': '0', 'step': '1', 'placeholder': '0'}),
        }

    def clean_whatsapp_group_invite(self):
        from .whatsapp_groups import validate_invite_link
        if self.instance.pk and self.add_prefix('whatsapp_group_invite') not in self.data:
            return self.instance.whatsapp_group_invite
        value = self.cleaned_data.get('whatsapp_group_invite', '').strip()
        validate_invite_link(value)
        return value

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['teacher'].required = False
        self.fields['teacher'].empty_label = 'اختر أستاذاً موجوداً'

    def save(self, commit=True):
        new_name = self.cleaned_data.get('new_teacher_name')
        if new_name:
            teacher = Teacher.get_or_create_by_name(new_name)     # الاسم غير فريد: لا نستعمل get_or_create
            self.instance.teacher = teacher
        return super().save(commit=commit)


class StudentForm(forms.ModelForm):
    """إضافة طالب: الحلقة اختيارية — تركها فارغة (أو اختيار «قائمة الانتظار») يُسجّله
    بلا حلقة، فلا تُسجَّل له سجلات حضور ولا غياب حتى يُسند إلى حلقة."""
    class Meta:
        model = Student
        fields = ['name', 'circle', 'birth_date', 'phone', 'phone_label',
                  'phone_alt1', 'phone_alt1_label', 'phone_alt2', 'phone_alt2_label', 'notes']
        labels = {
            'name': 'اسم الطالب',
            'circle': 'الحلقة (اتركها فارغة لقائمة الانتظار)',
            'birth_date': 'سنة الميلاد',
            'phone': 'الرقم الأساسي',
            'phone_label': 'صفة الرقم الأساسي',
            'phone_alt1': 'رقم احتياطي ١',
            'phone_alt1_label': 'صفة احتياطي ١',
            'phone_alt2': 'رقم احتياطي ٢',
            'phone_alt2_label': 'صفة احتياطي ٢',
            'notes': 'ملاحظات',
        }
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'الاسم الكامل'}),
            'circle': forms.Select(attrs={'required': False}),
            # السنة فقط: لا يُطلب اليوم ولا الشهر
            'birth_date': forms.NumberInput(attrs={
                'placeholder': str(timezone.localdate().year - 12),
                'min': 1940, 'max': timezone.localdate().year, 'step': 1,
                'inputmode': 'numeric'}),
            'phone': forms.TextInput(attrs={'placeholder': 'رقم الهاتف (اختياري)', 'dir': 'ltr'}),
            # رقمان احتياطيان: يُجرَّب الأول ثم الثاني فالثالث عند إرسال واتساب
            'phone_alt1': forms.TextInput(attrs={'placeholder': 'يُجرَّب إن تعذّر الأول', 'dir': 'ltr'}),
            'phone_alt2': forms.TextInput(attrs={'placeholder': 'ثم هذا إن تعذّر الاثنان', 'dir': 'ltr'}),
            # صلة القرابة قائمة منسدلة تُبنى في __init__ (PHONE_RELATIONS)
            'notes': forms.TextInput(attrs={'placeholder': 'رقم ولي الأمر، ملاحظات... (اختياري)'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # الحقل «سنة» لا «تاريخ»: نستبدله بحقل عدد صحيح يتعامل مع السنة مباشرة،
        # ونحوّل القيمة المخزّنة (تاريخ كامل) إلى سنتها عند العرض.
        year = self.instance.birth_date.year if (self.instance and self.instance.pk
                                                 and self.instance.birth_date) else None
        self.fields['birth_date'] = forms.IntegerField(
            label='سنة الميلاد', required=False, min_value=1940,
            max_value=timezone.localdate().year,
            widget=forms.NumberInput(attrs={
                'placeholder': str(timezone.localdate().year - 12),
                'min': 1940, 'max': timezone.localdate().year, 'step': 1,
                'inputmode': 'numeric'}),
            help_text='السنة فقط (مثال: 2013) — لا يُطلب اليوم ولا الشهر.',
            error_messages={
                'invalid': 'اكتب سنة الميلاد بأربعة أرقام (مثال: 2013).',
                'min_value': 'سنة الميلاد يجب أن تكون بعد 1940.',
                'max_value': 'سنة الميلاد لا يمكن أن تكون في المستقبل.',
            },
        )
        if year:
            self.initial['birth_date'] = year
        for name in ('phone_label', 'phone_alt1_label', 'phone_alt2_label'):
            current = getattr(self.instance, name, '') or ''
            choices = [('', '— صلة القرابة —')] + [(r, r) for r in PHONE_RELATIONS]
            if current and current not in PHONE_RELATIONS:
                choices.append((current, current))       # صفة قديمة: تبقى ظاهرة حتى تُغيَّر
            self.fields[name].widget = forms.Select(choices=choices)

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk:
            # نموذج قديم أو عميل لا يرسل حقول الصفة لا يمسح البيانات المخزّنة.
            # أما إرسال الحقل فارغاً فهو مسح مقصود ويُحفظ كما هو.
            for field in ('phone_label', 'phone_alt1_label', 'phone_alt2_label'):
                if self.add_prefix(field) not in self.data:
                    cleaned[field] = getattr(self.instance, field)
        for field in ('phone_label', 'phone_alt1_label', 'phone_alt2_label'):
            current = getattr(self.instance, field, '') or ''
            if not relation_allowed(cleaned.get(field) or '', current):
                self.add_error(field, PHONE_RELATION_ERROR)
        return cleaned

    def clean_birth_date(self):
        """سنة (عدد) ⇒ 1 يناير من تلك السنة؛ يُقبل أيضاً تاريخ كامل من عميل قديم."""
        value = self.cleaned_data.get('birth_date')
        if value in (None, ''):
            return None
        if hasattr(value, 'year') and not isinstance(value, int):
            return datetime.date(value.year, 1, 1)
        year = int(value)
        this_year = timezone.localdate().year
        if not (1940 <= year <= this_year):
            raise forms.ValidationError(f'سنة الميلاد يجب أن تكون بين 1940 و{this_year}.')
        return datetime.date(year, 1, 1)


class WhatsAppAbsentForm(forms.Form):
    date = forms.DateField(
        label='تاريخ الغياب',
        initial=timezone.localdate,          # دالة: تُحسب عند كل عرض (لا عند إقلاع الخادم)
        widget=forms.DateInput(attrs={'type': 'date'})
    )
    circle = forms.ModelChoiceField(
        queryset=Circle.objects.none(),
        required=False,
        label='الحلقة (اختياري)',
        empty_label='كل الحلقات'
    )
    message = forms.CharField(
        label='نص الرسالة',
        widget=forms.Textarea(attrs={
            'rows': 6,
            'placeholder': 'مثال: السلام عليكم ورحمة الله وبركاته\nحياكم الله\n🔴 لأخذ العلم قد تغيب ابنكم {student_name} عن المسجد اليوم {date}.\n👈🏻 يرجى منكم تبرير الغياب في المرات القادمة قبل الغياب\n    ولكم جزيل الشكر🌷\n\nإدارة المسجد',
        }),
        initial='🍀 السلام عليكم ورحمة الله وبركاته\n      حياكم الله\n🔴 لأخذ العلم قد تغيب ابنكم {student_name} عن المسجد اليوم {date}.\n👈🏻 يرجى منكم تبرير الغياب في المرات\n      القادمة قبل الغياب\n      ولكم جزيل الشكر🌷\n\nإدارة المسجد',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['circle'].queryset = Circle.objects.all()

    # المتغيّرات التي تمرّرها لوحة التحكم إلى str.format عند الإرسال
    PLACEHOLDERS = ('student_name', 'circle_name', 'date', 'week_absences', 'month_absences')

    def clean_message(self):
        """يتحقق من نص الرسالة قبل الإرسال: خطأ في الأقواس كان يُسقط خيط الإرسال بصمت بعد رسالة «بدأ الإرسال»."""
        text = self.cleaned_data['message']
        try:
            text.format(student_name='x', circle_name='x', date='2000-01-01', week_absences=0, month_absences=0)
        except (KeyError, IndexError, ValueError, AttributeError):
            raise forms.ValidationError(
                'نص الرسالة يحوي أقواساً { } غير صحيحة. المتغيّرات المسموحة فقط: '
                + ' '.join('{%s}' % name for name in self.PLACEHOLDERS)
                + ' — ولكتابة قوس حرفي استعمل {{ أو }}.')
        return text


class StudentMultipleChoiceField(forms.ModelMultipleChoiceField):
    """يعرض اسم الطالب مع اسم حلقته لتسهيل الاختيار من قائمة طويلة"""
    def label_from_instance(self, obj):
        # الحلقة قد تكون فارغة: طالب بلا حلقة (بعد حذف حلقته أو وضعه في الحاوية الفارغة)
        return f'{obj.name} — {obj.circle.name if obj.circle else "بلا حلقة"}'


class CourseForm(forms.ModelForm):
    # حقل اختياري لإضافة أستاذ/محاضر جديد مباشرة من نفس النموذج
    new_teacher_name = forms.CharField(
        label='أو أضف أستاذاً/محاضراً جديداً',
        max_length=150, required=False,
        widget=forms.TextInput(attrs={'placeholder': 'اسم الأستاذ الجديد (اختياري)'})
    )
    teachers = forms.ModelMultipleChoiceField(
        queryset=Teacher.objects.order_by('name'),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label='الأساتذة / المحاضرون المسؤولون',
    )
    students = StudentMultipleChoiceField(
        queryset=Student.objects.active().select_related('circle').order_by('circle__name', 'name'),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label='الطلاب المشاركون',
    )

    class Meta:
        model = Course
        fields = ['name', 'teachers', 'description', 'students']
        labels = {
            'name': 'اسم الدورة / الدرس',
            'teachers': 'الأساتذة / المحاضرون المسؤولون',
            'description': 'وصف مختصر',
        }
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'مثال: دورة تحسين التلاوة'}),
            'description': forms.TextInput(attrs={'placeholder': 'وصف مختصر (اختياري)'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['teachers'].required = False

    def save(self, commit=True):
        new_name = self.cleaned_data.get('new_teacher_name')
        course = super().save(commit=commit)
        if new_name:
            teacher = Teacher.get_or_create_by_name(new_name)
            course.teachers.add(teacher)
        return course


class ViewerAccountForm(forms.Form):
    """إنشاء حساب «مشاهد» يرى الإحصائيات والسبر فقط."""
    username = forms.CharField(label='اسم المستخدم', max_length=150,
                               widget=forms.TextInput(attrs={'placeholder': 'مثال: mushrif1', 'autocomplete': 'off'}))
    password = forms.CharField(label='كلمة المرور', min_length=8,
                               widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))

    def clean_username(self):
        from django.contrib.auth import get_user_model
        name = self.cleaned_data['username'].strip()
        if get_user_model().objects.filter(username=name).exists():
            raise forms.ValidationError('اسم المستخدم مستخدم مسبقاً.')
        return name

    def clean(self):
        """يطبّق AUTH_PASSWORD_VALIDATORS (الطول، الشائعة، الأرقام فقط، التشابه مع الاسم)."""
        cleaned = super().clean()
        password = cleaned.get('password')
        if password:
            from django.contrib.auth import get_user_model, password_validation
            user = get_user_model()(username=cleaned.get('username') or '')
            try:
                password_validation.validate_password(password, user=user)
            except forms.ValidationError as exc:
                self.add_error('password', exc)
        return cleaned
