# واجهة تطبيق الأساتذة — `halaqat/teacher_api.py`

> **عقد JSON مطابق حرفياً** لتطبيق Flutter: <https://github.com/ZAHERKRYEM/taha_apk>
>
> هذه طبقة مستقلة عن `halaqat/api` (واجهة REST العامة). التطبيق يتصل بها كما هي،
> بلا تعديل سطر واحد في كود Dart.

## النقاط التسع

| المسار | الطريقة | الوظيفة |
|---|---|---|
| `/api/teacher-app/login/` | POST | `{username, password}` ⇒ `{ok, token, circle}` |
| `/api/teacher-app/ping/` | GET | اختبار اتصال (توكن فقط) |
| `/api/teacher-app/circle/students/` | GET | `?date=` الطلاب + حالة اليوم + الأسابيع + آخر صفحة |
| `/api/teacher-app/circle/attendance/` | POST | حفظ حضور طلاب أو الأستاذ |
| `/api/teacher-app/circle/stats/` | GET | `?from=&to=` ملخص + جدول + اتجاه أسبوعي/شهري |
| `/api/teacher-app/recitations/add/` | POST | إضافة تسميع (+ سرد مع طالب) |
| `/api/teacher-app/recitations/update/` | POST | تعديل (يزامن شقّ السرد) |
| `/api/teacher-app/recitations/delete/` | POST | حذف (يحذف شقّي السرد معاً) |
| `/api/teacher-app/student-recitations/` | GET | `?student_id=` السجل + آخر صفحة |

## المصادقة

- الدخول بحساب Django مرتبط بأستاذ عبر `TeacherAccount`؛ حساب بلا ربط ⇒ 403.
- التوكن: HMAC-SHA256 موقَّع بـ`SECRET_KEY`، يحمل `user_id` ووقت الإصدار، **مدّته ٣٠ يوماً**،
  ولا يُخزَّن في القاعدة. `Bearer <token>` في كل طلب.
- تغيير `SECRET_KEY` يُبطل كل التوكنات (سلوك مقصود). لا جلسات ولا CSRF.
- **لا يوجد جدول ولا ترحيل جديد** — التوكن بلا حالة.

## البنية المتوقعة من التطبيق (مأخوذة من `lib/models.dart`)

- `circle` = `{id, name, teacher_name, student_count}`
- `history` = `{cells: [{date, status}], rate}` — `date` بصيغة `YYYY-MM-DD`
- `summary` = `{present, late, absent, excused, sessions, unrecorded, rate}`
- `weekly` = `[{start, rate}]` · `monthly` = `[{month, rate}]` (`YYYY-MM`)
- `recitation` = `{id, student_id, date, kind, mode, from_page, to_page, surah, surah_name, range_display, grade, notes, ayah_count}`
- كل استجابة: `{ok: true, ...}` أو `{ok: false, error: "..."}` برمز 4xx مناسب.

## القواعد المشتركة مع الموقع

- **لا مصدرين للحقيقة:** التسميع يمرّ على `views._parse_recitation_post` نفسه،
  و`_last_recited_page` و`_twin_of` و`_attendance_history` مستخدمة كما هي.
- **الاستبعاد:** المفصول والمنتظر والموقوف لا يظهرون ولا يُسجَّل لهم حضور.
- **حصر النطاق:** الأستاذ يرى حلقه فقط (أساسية + بديلة)؛ طالب حلقة أخرى ⇒ 403.
- **وضع السور:** آخر جزأين فقط (٦٧–١١٤)، وقيد «الحفظ الجديد» تصاعدي بلا تخطٍّ.
- **منع التكرار:** `client_uid` يُعاد به السجل نفسه (`duplicate: true`) — ضروري
  للعمليات المؤجَّلة في طابور التطبيق عند انقطاع الشبكة.

## CORS

رؤوس CORS + `OPTIONS` (preflight بـ204) على كل نقطة، لأن نسخة الويب من التطبيق
(Flutter web) تُقدَّم من منفذ/نطاق آخر. `Cache-Control: no-store` على كل استجابة.

## التحقق

- `52` اختباراً في `halaqat/tests_teacher_api.py` (154 إجمالاً كلها ناجحة).
- فحص HTTP حقيقي: دخول، توكن، حضور، إحصاءات، تسميع، سرد، حذف مزدوج، CORS،
  ورفض التوكن المزوَّر/المنتهي.

## صفات الأرقام والمراسلة (واجهة «جهات الاتصال»)

كل طالب يصله في `circle/students/`:

```json
{
  "id": 12, "name": "أحمد", "notes": "يسكن قريباً من المسجد",
  "phones": [
    {"key": "primary", "label": "الأب",  "number": "0911111111", "order": 1},
    {"key": "alt1",    "label": "الأم",  "number": "0922222222", "order": 2},
    {"key": "alt2",    "label": "الجد",  "number": "0933333333", "order": 3}
  ]
}
```

- الترتيب هو ترتيب التجربة في واتساب: الأساسي ثم احتياطي ١ ثم احتياطي ٢.
- الأرقام الفارغة والمكرّرة تُحذف، والصفة الفارغة تُملأ افتراضياً
  (الطالب / الأب / الأم) — كل ذلك في `Student.phone_entries()` مصدراً واحداً.
- التطبيق يستخدمه في شاشتين: **جهات الاتصال** (زر واتساب + اتصال لكل رقم)
  و**بطاقة الحضور** (شرائح تواصل سريعة بلا مغادرة الشاشة).

### أعمدة الإكسل المدعومة (ورقة «الطلاب»)

| المعرّف | اسم الطالب | الحلقة | الرقم الأساسي | رقم احتياطي ١ | رقم احتياطي ٢ | ملاحظات | صفة الرقم الأساسي | صفة احتياطي ١ | صفة احتياطي ٢ |
|---|---|---|---|---|---|---|---|---|---|

الاستيراد يتعرّف على الأعمدة **بأسمائها لا بترتيبها**، ويقبل أيضاً ورقة التصدير
القديمة (م/الهاتف/تاريخ الانضمام). والتصدير يُخرج عمود صفة بجوار كل رقم.
