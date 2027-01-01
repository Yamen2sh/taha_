"""يولّد docs/API_APP.md (مرجع الواجهة الموحَّدة: الأدوار والقدرات والمسارات) من الكود نفسه."""
from pathlib import Path

from django.core.management.base import BaseCommand

from halaqat import app_api, permissions as P

ROLES = [P.ROLE_DEVELOPER, P.ROLE_ADMIN, P.ROLE_TEACHER, P.ROLE_TEACHER_SABR, P.ROLE_VIEWER]
ROLE_DESC = {
    P.ROLE_DEVELOPER: 'كل شيء، وحده يدير حسابات الأساتذة وأدوات المطوّر والنسخ الاحتياطي',
    P.ROLE_ADMIN: 'يدير الطلاب والحلقات والأساتذة والدورات والمشاهدين والمساعد الإحصائي وواتساب؛ بلا مطوّر ولا حسابات الأساتذة',
    P.ROLE_TEACHER: 'حلقاته ودوراته فقط: حضور وتسميع وإحصاءات وغائبون؛ يطّلع على السبر',
    P.ROLE_TEACHER_SABR: 'كالأستاذ + يضيف السبر ويعدّله لطلاب حلقاته (دون حذف)',
    P.ROLE_VIEWER: 'إحصاءات وسبر (إضافة وتعديل) لكل الطلاب',
}


class Command(BaseCommand):
    help = 'يولّد docs/API_APP.md من جدول مسارات الواجهة وصلاحياتها'

    def add_arguments(self, parser):
        parser.add_argument('--out', default='docs/API_APP.md')

    def handle(self, *args, **opts):
        out = ['# واجهة التطبيق الموحَّدة `/api/app/v1/`\n',
               '> مولَّد آلياً بالأمر `python manage.py gen_api_docs` — لا تعدّله يدوياً. التوثيق التفاعلي: `/api/docs/` (للمدير).\n',
               '## الاستخدام\n',
               '1. `POST /api/app/v1/auth/login/` بـ `{"username","password"}` ⇒ `{"ok":true,"token":"…","user":{role,capabilities,…}}`.',
               '2. كل طلب بعدها بترويسة `Authorization: Bearer <token>`. التوكن صالح 30 يوماً ويسقط بتغيير كلمة المرور أو تعطيل الحساب.',
               '3. `GET /me/` يعيد الدور والقدرات و`features` (التبويبات المقترحة)؛ **ابنِ واجهة التطبيق من `capabilities` لا من اسم الدور**، فالدور قد يتغيّر دون إعادة دخول.',
               '4. الردّ دائماً `{"ok":true,…}` أو `{"ok":false,"error":"نص عربي"}` مع رمز HTTP (400 بيانات، 401 توكن، 403 صلاحية/نطاق، 404، 409 تعارض، 429 كثرة محاولات).',
               '5. التواريخ `YYYY-MM-DD`، وسنة الميلاد رقم. ملفات التصدير تُرجع CSV/PDF مع `Content-Disposition`.\n',
               '6. ملاحظات الطلاب: تفاصيل الحقول والصلاحيات في [`STUDENT_NOTES_API.md`](STUDENT_NOTES_API.md).\n',
               '## الأدوار\n', '| الدور | المعرّف | ما يستطيعه |\n|---|---|---|']
        out += [f'| {P.ROLE_LABELS[r]} | `{r}` | {ROLE_DESC[r]} |' for r in ROLES]
        out += ['\n## مصفوفة القدرات\n',
                '| القدرة | الوصف | ' + ' | '.join(P.ROLE_LABELS[r] for r in ROLES) + ' |',
                '|---|---|' + '|'.join(':-:' for _ in ROLES) + '|']
        for cap, desc in P.CAPABILITIES.items():
            out.append(f'| `{cap}` | {desc} | ' + ' | '.join(
                '✅' if cap in P.capabilities_of_role(r) else '—' for r in ROLES) + ' |')
        out.append('\n## المسارات\n')
        tags = {}
        for r in app_api.ROUTES:
            tags.setdefault(r['tag'], []).append(r)
        for tag, routes in tags.items():
            out += [f'### {tag}\n', '| الطريقة | المسار | القدرة | الوصف |', '|---|---|---|---|']
            for r in routes:
                url = '/api/app/v1/' + r['path'].replace('<int:', '{').replace('>', '}')
                cap = f"`{r['cap']}`" if r['cap'] else 'أي حساب'
                out.append(f"| {r['method']} | `{url}` | {cap} | {r['summary']} |")
            out.append('')
        path = Path(opts['out'])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(out), encoding='utf-8')
        self.stdout.write(f'{len(app_api.ROUTES)} مساراً ← {path}')
