# واجهة التطبيق الموحَّدة `/api/app/v1/`

> مولَّد آلياً من `halaqat/app_api.py` و`halaqat/permissions.py` — لا تعدّله يدوياً. التوثيق التفاعلي: `/api/docs/` (للمدير).

## الاستخدام

1. `POST /api/app/v1/auth/login/` بـ `{"username","password"}` ⇒ `{"ok":true,"token":"…","user":{role,capabilities,…}}`.
2. كل طلب بعدها بترويسة `Authorization: Bearer <token>`. التوكن صالح 30 يوماً ويسقط بتغيير كلمة المرور أو تعطيل الحساب.
3. `GET /me/` يعيد الدور والقدرات و`features` (التبويبات المقترحة)؛ **ابنِ واجهة التطبيق من `capabilities` لا من اسم الدور**، فالدور قد يتغيّر (مثلاً يُمنح الأستاذ صلاحية السبر) دون إعادة دخول.
4. الردّ دائماً `{"ok":true,…}` أو `{"ok":false,"error":"نص عربي"}` مع رمز HTTP (400 بيانات، 401 توكن، 403 صلاحية/نطاق، 404، 409 تعارض، 429 كثرة محاولات).
5. التواريخ `YYYY-MM-DD`، وسنة الميلاد رقم (مثل 2012).

## الأدوار

| الدور | المعرّف | ما يستطيعه |
|---|---|---|
| إداري ومطوّر | `developer` | كل شيء، وحده يدير حسابات الأساتذة وأدوات المطوّر والنسخ الاحتياطي |
| إداري | `admin` | يدير الطلاب والحلقات والأساتذة والدورات والمساعد الإحصائي؛ بلا مطوّر ولا حسابات |
| أستاذ | `teacher` | حلقاته فقط: حضور وتسميع وإحصاءات وغائبون؛ يطّلع على السبر |
| أستاذ (يضيف السبر) | `teacher_sabr` | كالأستاذ + يضيف السبر ويعدّله لطلاب حلقاته (دون حذف) |
| مشاهد | `viewer` | إحصاءات وسبر (إضافة وتعديل) لكل الطلاب |

## مصفوفة القدرات

| القدرة | الوصف | إداري ومطوّر | إداري | أستاذ | أستاذ (يضيف السبر) | مشاهد |
|---|---|:-:|:-:|:-:|:-:|:-:|
| `circles.read` | عرض الحلقات وطلابها وحضور اليوم | ✅ | ✅ | ✅ | ✅ | — |
| `attendance.write` | تسجيل حضور الطلاب والأستاذ | ✅ | ✅ | ✅ | ✅ | — |
| `students.read` | البحث عن الطلاب وعرض ملف الطالب | ✅ | ✅ | ✅ | ✅ | ✅ |
| `students.contacts` | رؤية أرقام هواتف الطلاب | ✅ | ✅ | ✅ | ✅ | — |
| `students.edit` | تعديل بيانات الطالب (الأستاذ: طلاب حلقته، دون نقله) | ✅ | ✅ | ✅ | ✅ | — |
| `recitation.write` | تسجيل التسميع وتعديله وحذفه | ✅ | ✅ | ✅ | ✅ | — |
| `sabr.read` | الاطلاع على السبر | ✅ | ✅ | ✅ | ✅ | ✅ |
| `sabr.add` | إضافة سبر | ✅ | ✅ | — | ✅ | ✅ |
| `sabr.update` | تعديل سبر | ✅ | ✅ | — | ✅ | ✅ |
| `sabr.delete` | حذف سبر | ✅ | ✅ | — | — | — |
| `stats.read` | الإحصائيات | ✅ | ✅ | ✅ | ✅ | ✅ |
| `absentees.read` | قائمة الغائبين | ✅ | ✅ | ✅ | ✅ | — |
| `courses.read` | عرض الدورات وحضورها | ✅ | ✅ | ✅ | ✅ | — |
| `teachers.read` | عرض الأساتذة | ✅ | ✅ | ✅ | ✅ | — |
| `students.manage` | إضافة الطلاب وفصلهم وإعادتهم ونقلهم وقائمة الانتظار | ✅ | ✅ | — | — | — |
| `circles.manage` | إضافة الحلقات وتعديلها وحذفها وترتيبها وربط الأساتذة بها | ✅ | ✅ | — | — | — |
| `teachers.manage` | إضافة الأساتذة وتعديلهم وحذفهم | ✅ | ✅ | — | — | — |
| `courses.manage` | إدارة الدورات | ✅ | ✅ | — | — | — |
| `assistant.use` | المساعد الإحصائي | ✅ | ✅ | — | — | — |
| `phones.manage` | صفحة أرقام الطلاب وتصديرها | ✅ | ✅ | — | — | — |
| `accounts.manage` | إدارة حسابات الأساتذة وصلاحياتهم (ومنها صلاحية السبر) | ✅ | — | — | — | — |
| `developer.tools` | أدوات المطوّر: الترحيلات والكاش والذكاء الاصطناعي ونقل البيانات | ✅ | — | — | — | — |
| `backup.send` | إرسال النسخة الاحتياطية | ✅ | — | — | — | — |

## المسارات

### الدخول

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| POST | `/api/app/v1/auth/login/` | أي حساب | دخول بحساب الموقع ⇒ توكن + الدور والقدرات |
| GET | `/api/app/v1/ping/` | أي حساب | اختبار اتصال عام |
| GET | `/api/app/v1/me/` | أي حساب | بيانات الحساب: الدور والقدرات والحلقات المتاحة |

### الحلقات والحضور

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/circles/` | `circles.read` | الحلقات المتاحة للحساب |
| GET | `/api/app/v1/circles/{circle_id}/day/` | `circles.read` | طلاب الحلقة وحالة حضور يوم |
| POST | `/api/app/v1/circles/{circle_id}/attendance/` | `attendance.write` | حفظ حضور طلاب الحلقة أو أستاذها |
| GET | `/api/app/v1/circles/{circle_id}/stats/` | `stats.read` | إحصاءات حلقة في فترة |
| GET | `/api/app/v1/absentees/` | `absentees.read` | الغائبون والمتأخرون والمستأذنون في يوم |

### الطلاب

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/students/` | `students.read` | بحث وقائمة الطلاب |
| GET | `/api/app/v1/students/{student_id}/` | `students.read` | ملف الطالب: حضوره ونسبه وتسميعه وسبره |
| POST | `/api/app/v1/students/{student_id}/update/` | `students.edit` | تعديل بيانات الطالب |

### التسميع

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/students/{student_id}/recitations/` | `students.read` | تسميعات طالب |
| POST | `/api/app/v1/recitations/add/` | `recitation.write` | إضافة تسميع |
| POST | `/api/app/v1/recitations/update/` | `recitation.write` | تعديل تسميع |
| POST | `/api/app/v1/recitations/delete/` | `recitation.write` | حذف تسميع (وشقّ السرد المرتبط) |

### السبر

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/students/{student_id}/sabr/` | `sabr.read` | سبر طالب: آخر السبر والسجل |
| POST | `/api/app/v1/students/{student_id}/sabr/add/` | `sabr.add` | إضافة سبر لطالب |
| POST | `/api/app/v1/sabr/{sabr_id}/update/` | `sabr.update` | تعديل سبر |
| POST | `/api/app/v1/sabr/{sabr_id}/delete/` | `sabr.delete` | حذف سبر |

### الإحصائيات

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/stats/` | `stats.read` | إحصائيات الحضور والسبر في فترة (بنفس فلاتر صفحة الإحصائيات) |

### الدورات والأساتذة

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/courses/` | `courses.read` | الدورات |
| GET | `/api/app/v1/teachers/` | `teachers.read` | الأساتذة (الأستاذ يرى نفسه فقط) |

### إدارة الطلاب

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| POST | `/api/app/v1/students/create/` | `students.manage` | إضافة طالب (بلا حلقة ⇒ قائمة الانتظار) |
| POST | `/api/app/v1/students/{student_id}/withdraw/` | `students.manage` | فصل طالب (السجل محفوظ) |
| POST | `/api/app/v1/students/reinstate/` | `students.manage` | إعادة طالب مفصول لحلقة أو للحاوية |
| POST | `/api/app/v1/students/move/` | `students.manage` | نقل طالب بين الحلقات |
| POST | `/api/app/v1/students/waiting/move/` | `students.manage` | إسناد طالب من قائمة الانتظار إلى حلقة |
| GET | `/api/app/v1/students/withdrawn/` | `students.manage` | المفصولون (شكل مختصر) |

### إدارة الحلقات والأساتذة

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| POST | `/api/app/v1/circles/create/` | `circles.manage` | إضافة حلقة |
| POST | `/api/app/v1/circles/{circle_id}/update/` | `circles.manage` | تعديل حلقة |
| POST | `/api/app/v1/circles/{circle_id}/delete/` | `circles.manage` | حذف حلقة (طلابها يبقون بلا حلقة وسجلاتهم محفوظة) |
| POST | `/api/app/v1/circles/reorder/` | `circles.manage` | ترتيب عرض الحلقات |
| POST | `/api/app/v1/circles/{circle_id}/teacher/` | `circles.manage` | ربط أستاذ بحلقة (دائم أو بديل ليوم) |
| POST | `/api/app/v1/teachers/create/` | `teachers.manage` | إضافة أستاذ |
| POST | `/api/app/v1/teachers/{teacher_id}/update/` | `teachers.manage` | تعديل أستاذ |
| POST | `/api/app/v1/teachers/{teacher_id}/delete/` | `teachers.manage` | حذف أستاذ (لا يُحذف إن كان مرتبطاً بحلقة أو دورة) |
| POST | `/api/app/v1/courses/create/` | `courses.manage` | إضافة دورة |

### المساعد الإحصائي

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| POST | `/api/app/v1/assistant/ask/` | `assistant.use` | سؤال بالعربية ⇒ جدول إحصائي |
| POST | `/api/app/v1/assistant/run/` | `assistant.use` | تنفيذ مواصفة جاهزة (البناء اليدوي) |
| GET | `/api/app/v1/assistant/meta/` | `assistant.use` | حقول الفلاتر والعمليات والمقاييس المتاحة للبناء اليدوي |

### الحسابات (المطوّر)

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/accounts/teachers/` | `accounts.manage` | حسابات الأساتذة وصلاحياتهم |
| POST | `/api/app/v1/accounts/teachers/{account_id}/sabr/` | `accounts.manage` | منح/سحب صلاحية إضافة السبر لأستاذ |
| POST | `/api/app/v1/accounts/teachers/{account_id}/active/` | `accounts.manage` | تفعيل/تعطيل حساب أستاذ |
| POST | `/api/app/v1/accounts/teachers/{account_id}/password/` | `accounts.manage` | تغيير كلمة مرور حساب أستاذ |

### المطوّر

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/developer/schema/` | `developer.tools` | حالة الترحيلات والمخطط |
| POST | `/api/app/v1/developer/migrate/` | `developer.tools` | تطبيق الترحيلات المعلّقة |
| POST | `/api/app/v1/developer/cache/refresh/` | `developer.tools` | تحديث الكاش |
| POST | `/api/app/v1/developer/ai/save/` | `developer.tools` | حفظ إعدادات المساعد (البرومت) |
| POST | `/api/app/v1/developer/ai/test/` | `developer.tools` | اختبار اتصال الذكاء الاصطناعي |
| POST | `/api/app/v1/developer/backup/telegram/` | `backup.send` | إرسال نسخة احتياطية إلى تلغرام |
