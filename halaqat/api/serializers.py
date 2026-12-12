"""محوّلات (serializers) واجهة الأستاذ — كل حقل هنا له معنى واضح للعميل."""
from rest_framework import serializers

from ..models import Attendance, Circle, Student, Teacher


class TeacherBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Teacher
        fields = ('id', 'name', 'phone')


class CircleBriefSerializer(serializers.ModelSerializer):
    """بطاقة الحلقة كما تظهر في قائمة حلقات الأستاذ."""

    teacher = TeacherBriefSerializer(read_only=True)
    students_count = serializers.IntegerField(source='current_student_count', read_only=True)
    today = serializers.SerializerMethodField()

    class Meta:
        model = Circle
        fields = ('id', 'name', 'description', 'display_order', 'teacher',
                  'students_count', 'today')

    def get_today(self, obj):
        return self.context.get('today_by_circle', {}).get(obj.id, {})


class StudentSerializer(serializers.ModelSerializer):
    """بيانات الطالب كما يحتاجها الأستاذ (بلا حقول حساسة)."""

    circle_id = serializers.IntegerField(read_only=True)
    circle_name = serializers.CharField(source='circle.name', read_only=True)
    age = serializers.IntegerField(read_only=True)
    birth_year = serializers.IntegerField(read_only=True)
    # الأرقام بصفاتها وترتيب تجربتها — يُبنى من Student.phone_entries() فلا تتكرر
    # القاعدة في العميل (ترتيب الاحتياطي، إزالة الفارغ والمكرر، الصفة الافتراضية).
    phones = serializers.SerializerMethodField()

    def get_phones(self, obj):
        return obj.phone_entries()

    class Meta:
        model = Student
        fields = ('id', 'name', 'phone', 'phone_label',
                  'phone_alt1', 'phone_alt1_label',
                  'phone_alt2', 'phone_alt2_label', 'phones', 'notes',
                  'birth_date', 'birth_year', 'age', 'circle_id', 'circle_name')


class CircleStudentRowSerializer(serializers.Serializer):
    """صف الطالب في صفحة الحلقة: بياناته + حالة اليوم + آخر 4 أسابيع."""

    student = StudentSerializer(read_only=True)
    status = serializers.CharField(allow_blank=True, allow_null=True)
    status_display = serializers.CharField(allow_blank=True)
    history = serializers.JSONField(allow_null=True)
    rate_30 = serializers.IntegerField(allow_null=True)
    last_page = serializers.IntegerField(allow_null=True)
    last_recitation_on = serializers.DateField(allow_null=True)
    last_sabr_on = serializers.DateField(allow_null=True)


class AttendanceSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = Attendance
        fields = ('id', 'student', 'date', 'status', 'status_display', 'recorded_at')
        read_only_fields = ('recorded_at',)


class AttendanceWriteSerializer(serializers.Serializer):
    """تسجيل/تعديل حالة طالب واحد أو مجموعة طلاب في يوم واحد."""

    STATUSES = [c[0] for c in Attendance.STATUS_CHOICES]

    date = serializers.DateField()
    status = serializers.ChoiceField(choices=STATUSES)
    student_id = serializers.IntegerField(required=False)
    student_ids = serializers.ListField(child=serializers.IntegerField(), required=False,
                                        allow_empty=False)

    def validate(self, attrs):
        if not attrs.get('student_id') and not attrs.get('student_ids'):
            raise serializers.ValidationError('أرسل student_id أو student_ids.')
        if attrs.get('student_id') and attrs.get('student_ids'):
            raise serializers.ValidationError('أرسل أحد الحقلين لا كليهما.')
        return attrs
