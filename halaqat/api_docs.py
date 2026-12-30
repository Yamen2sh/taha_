"""OpenAPI documentation for the existing mobile and session-based teacher APIs.

These routes are regular Django views, so the schema is maintained explicitly rather
than assuming DRF can infer function-view payloads or the mobile bearer scheme.
"""
from copy import deepcopy

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET


def ref(name):
    return {'$ref': '#/components/schemas/' + name}


def json_body(schema, description=''):
    return {'required': True, 'description': description,
            'content': {'application/json': {'schema': schema}}}


def response(description, schema=None):
    result = {'description': description}
    if schema is not None:
        result['content'] = {'application/json': {'schema': schema}}
    return result


def param(name, description, required=False, schema=None, location='query'):
    return {'name': name, 'in': location, 'required': required,
            'description': description, 'schema': schema or {'type': 'string'}}


def operation(summary, *, tag='تطبيق الأستاذ', secured=True, body=None, params=None,
              result=None, description='', session=False):
    op = {'summary': summary, 'tags': [tag], 'description': description,
          'responses': {'200': response('نجح الطلب', result or {'type': 'object'}),
                        '400': response('بيانات غير صالحة'),
                        '401': response('المصادقة مطلوبة أو انتهت صلاحيتها'),
                        '403': response('غير مصرح بالحساب أو النطاق')}}
    if secured:
        op['security'] = [{'sessionAuth' if session else 'bearerAuth': []}]
    else:
        op['security'] = []
    if body is not None:
        op['requestBody'] = json_body(body)
    if params:
        op['parameters'] = params
    return op


DATE = {'type': 'string', 'format': 'date', 'example': '2026-01-01'}
ID = {'type': 'integer', 'minimum': 1}
STATUS = {'type': 'string', 'enum': ['present', 'late', 'excused', 'absent']}

SCHEMAS = {
    'PingResult': {'type': 'object', 'required': ['ok', 'server', 'version', 'today'],
                   'properties': {'ok': {'type': 'boolean'}, 'server': {'type': 'string'},
                                  'version': {'type': 'string'}, 'today': DATE}},
    'Login': {'type': 'object', 'required': ['username', 'password'], 'properties': {
        'username': {'type': 'string'}, 'password': {'type': 'string', 'format': 'password'}}},
    'LoginResult': {'type': 'object', 'required': ['ok', 'token', 'circle'], 'properties': {
        'ok': {'type': 'boolean'}, 'token': {'type': 'string'}, 'circle': ref('Circle'),
        'circles': {'type': 'array', 'items': ref('Circle'),
                    'description': 'كل حلقات الحساب: الأساسية ثم المؤقتة. مرّر circle_id لاختيار إحداها.'}}},
    'Circle': {'type': 'object', 'properties': {
        'id': ID, 'name': {'type': 'string'}, 'teacher_name': {'type': 'string'},
        'student_count': {'type': 'integer'}}},
    'Phone': {'type': 'object', 'properties': {
        'key': {'type': 'string'}, 'label': {'type': 'string'}, 'number': {'type': 'string'},
        'display': {'type': 'string'}, 'wa': {'type': 'string'}, 'order': {'type': 'integer'}}},
    'StudentRow': {'type': 'object', 'properties': {
        'id': ID, 'name': {'type': 'string'}, 'notes': {'type': 'string'},
        'phones': {'type': 'array', 'items': ref('Phone')},
        'status': {'type': 'string', 'enum': ['present', 'late', 'excused', 'absent'], 'nullable': True},
        'history': {'type': 'object'}, 'history_rate': {'type': 'integer', 'nullable': True},
        'last_page': {'type': 'integer', 'nullable': True}}},
    'StudentsResult': {'type': 'object', 'properties': {
        'ok': {'type': 'boolean'}, 'date': DATE, 'circle': ref('Circle'),
        'teacher': {'type': 'object', 'nullable': True},
        'students': {'type': 'array', 'items': ref('StudentRow')}}},
    'AttendanceRecord': {'type': 'object', 'required': ['student_id', 'status'],
                         'properties': {'student_id': ID, 'status': STATUS}},
    'AttendanceRequest': {'type': 'object', 'required': ['date'], 'properties': {
        'date': DATE, 'records': {'type': 'array', 'items': ref('AttendanceRecord')},
        'student_id': ID, 'status': STATUS, 'kind': {'type': 'string', 'enum': ['teacher']}},
        'description': 'أرسل records، أو student_id وstatus، أو kind=teacher وstatus.'},
    'AttendanceResult': {'type': 'object', 'properties': {
        'ok': {'type': 'boolean'}, 'date': DATE, 'saved': {'type': 'array', 'items': ID},
        'rejected': {'type': 'array', 'items': {'type': 'object'}}, 'teacher': {'type': 'object'}}},
    'RecitationInput': {'type': 'object', 'required': ['from_page'], 'properties': {
        'date': DATE, 'kind': {'type': 'string', 'enum': ['new', 'review', 'reading'], 'default': 'new'},
        'mode': {'type': 'string', 'enum': ['pages', 'surah'], 'default': 'pages'},
        'from_page': {'type': 'integer', 'minimum': 1, 'maximum': 604},
        'to_page': {'type': 'integer', 'minimum': 1, 'maximum': 604},
        'surah': {'type': 'integer', 'description': 'مطلوبة عند اختيار وضع السور.'},
        'grade': {'type': 'string', 'enum': ['', 'excellent', 'very_good', 'good', 'acceptable', 'repeat']},
        'partner_id': {'type': 'integer', 'description': 'طالب السرد؛ مع kind=review فقط.'},
        'naqarat': {'type': 'integer', 'minimum': 0, 'maximum': 999, 'description': 'عدد النقرات'},
        'raddat': {'type': 'integer', 'minimum': 0, 'maximum': 999, 'description': 'عدد الردّات'},
        'notes': {'type': 'string', 'maxLength': 255}}},
    'RecitationAdd': {'allOf': [ref('RecitationInput'), {'type': 'object', 'required': ['student_id'],
        'properties': {'student_id': ID, 'client_uid': {'type': 'string', 'maxLength': 60,
        'description': 'معرّف اختياري لتفادي تكرار الإضافة عند إعادة الطلب.'}}}]},
    'RecitationUpdate': {'allOf': [ref('RecitationInput'), {'type': 'object', 'required': ['id'],
        'properties': {'id': ID}}]},
    'RecitationDelete': {'type': 'object', 'required': ['id'], 'properties': {'id': ID}},
    'SessionAttendance': {'type': 'object', 'required': ['date', 'status'], 'properties': {
        'date': DATE, 'status': STATUS, 'student_id': ID,
        'student_ids': {'type': 'array', 'items': ID, 'minItems': 1}},
        'description': 'أرسل student_id أو student_ids، وليس كليهما.'},
}

SESSION = 'واجهة الجلسة (DRF)'
SESSION_DESC = ('تستخدم جلسة الموقع نفسها، وليس توكن تطبيق الهاتف. للطلبات المعدِّلة يلزم '
                'ترويسة X-CSRFToken مع ملف تعريف CSRF. ترسل واجهة Swagger القيمة تلقائيًا عند توافرها.')
CIRCLE_PARAM = param('circle_id', 'معرّف الحلقة', True, ID, 'path')

PATHS = {
    '/api/teacher-app/login/': {'post': operation('دخول التطبيق', secured=False, body=ref('Login'),
        result=ref('LoginResult'), description='أدخل بيانات حساب مربوط بأستاذ وحلقة؛ انسخ token ثم استخدم Authorize.')},
    '/api/teacher-app/ping/': {'get': operation('اختبار الاتصال العام', secured=False,
        result=ref('PingResult'), description='لا يتطلب توكنًا ولا يختبر صلاحيته أو اتصال قاعدة البيانات.')},
    '/api/teacher-app/circle/students/': {'get': operation('طلاب الحلقة وحالاتهم',
        params=[param('date', 'التاريخ اختياري؛ الافتراضي اليوم.', schema=DATE)], result=ref('StudentsResult'),
        description='تعرض حلقة الحساب الأولى، أو المحددة بالمعامل circle_id (ويُقبل في كل نقاط circle/)؛ البيانات بحسب الطلاب الموجودين حاليًا.')},
    '/api/teacher-app/circle/attendance/': {'post': operation('حفظ الحضور', body=ref('AttendanceRequest'),
        result=ref('AttendanceResult'), description='قد ينجح حفظ بعض الطلاب ويُرفض آخرون؛ افحص saved وrejected.')},
    '/api/teacher-app/circle/stats/': {'get': operation('إحصاءات الحلقة في فترة',
        params=[param('from', 'بداية الفترة', True, DATE), param('to', 'نهاية الفترة', True, DATE)])},
    '/api/teacher-app/recitations/add/': {'post': operation('إضافة تسميع', body=ref('RecitationAdd'))},
    '/api/teacher-app/recitations/update/': {'post': operation('تعديل تسميع', body=ref('RecitationUpdate'))},
    '/api/teacher-app/recitations/delete/': {'post': operation('حذف تسميع', body=ref('RecitationDelete'),
        description='الحذف فعلي؛ وقد يحذف سجل السرد المرتبط أيضًا.')},
    '/api/teacher-app/student-recitations/': {'get': operation('تسميعات طالب', params=[
        param('student_id', 'معرّف الطالب', True, ID),
        param('limit', 'العدد المطلوب؛ الحد الأقصى 200.', schema={'type': 'integer', 'minimum': 1, 'maximum': 200})])},
    '/api/v1/teacher/circles/': {'get': operation('الحلقات المتاحة', tag=SESSION, session=True, description=SESSION_DESC)},
    '/api/v1/teacher/circles/{circle_id}/': {'get': operation('بيانات حلقة', tag=SESSION, session=True,
        description=SESSION_DESC, params=[CIRCLE_PARAM, param('date', 'التاريخ اختياري.', schema=DATE)]),
        'post': operation('حفظ حضور الحلقة (مسار بديل)', tag=SESSION, session=True,
        description=SESSION_DESC, params=[CIRCLE_PARAM], body=ref('SessionAttendance'))},
    '/api/v1/teacher/circles/{circle_id}/attendance/': {'post': operation('حفظ حضور الحلقة', tag=SESSION,
        session=True, description=SESSION_DESC, params=[CIRCLE_PARAM], body=ref('SessionAttendance'))},
    '/api/v1/teacher/stats/': {'get': operation('إحصاءات الطلاب', tag=SESSION, session=True,
        description=SESSION_DESC, params=[param('circle', 'معرّف الحلقة أو all.'),
        param('from', 'بداية الفترة', schema=DATE), param('to', 'نهاية الفترة', schema=DATE),
        param('sort', 'الترتيب'), param('dir', 'الاتجاه', schema={'type': 'string', 'enum': ['asc', 'desc']}),
        param('age_min', 'الحد الأدنى للعمر', schema={'type': 'integer'}),
        param('age_max', 'الحد الأعلى للعمر', schema={'type': 'integer'}),
        param('q', 'بحث عن الاسم'), param('page', 'رقم الصفحة', schema={'type': 'integer', 'minimum': 1})])},
    '/api/v1/teacher/stats/meta/': {'get': operation('خيارات وفترة الإحصاءات', tag=SESSION,
        session=True, description=SESSION_DESC)},
}

# الواجهة الموحَّدة لكل الأدوار: تُولَّد وثائقها من جدول مساراتها (القدرة والأدوار لكل نقطة)
from . import app_api  # noqa: E402
PATHS.update(app_api.openapi_paths())

# نقطة الاتصال العامة لا تعيد أخطاء المصادقة.
PATHS['/api/teacher-app/ping/']['get']['responses'] = {
    '200': response('الخادم يستجيب', ref('PingResult'))}

SCHEMA = {
    'openapi': '3.0.3',
    'info': {'title': 'واجهة مسجد طه للأساتذة', 'version': '1.0.0',
        'description': ('الواجهة الموحَّدة /api/app/v1/ تخدم كل الأدوار (إداري ومطوّر، إداري، أستاذ، أستاذ يضيف السبر) بتوكن Bearer؛ '
                        'سجّل الدخول من /api/app/v1/auth/login/ ثم Authorize. '
                        'واجهة تطبيق الهاتف القديمة تستخدم Bearer، وواجهة /api/v1/teacher/ تستخدم جلسة الموقع. '
                        'نتائج التجربة والحفظ تؤثر في قاعدة البيانات الفعلية. التوكن صالح 30 يومًا.')},
    'tags': ([{'name': 'تطبيق الأستاذ'}, {'name': SESSION}]
             + [{'name': n} for n in dict.fromkeys(r['tag'] for r in app_api.ROUTES)]),
    'paths': PATHS,
    'components': {'securitySchemes': {
        'bearerAuth': {'type': 'http', 'scheme': 'bearer', 'bearerFormat': 'Token'},
        'sessionAuth': {'type': 'apiKey', 'in': 'cookie', 'name': 'sessionid',
                        'description': 'جلسة الموقع؛ افتح الصفحة بعد تسجيل الدخول.'},
    }, 'schemas': SCHEMAS},
}


@login_required
@ensure_csrf_cookie
@require_GET
def swagger_ui(request):
    return render(request, 'halaqat/api_docs.html')


@login_required
@require_GET
def openapi_schema(request):
    schema = deepcopy(SCHEMA)
    # Respect an application mounted below a URL prefix without trusting a Host header.
    schema['servers'] = [{'url': request.META.get('SCRIPT_NAME', '') or '/'}]
    return JsonResponse(schema, json_dumps_params={'ensure_ascii': False})
