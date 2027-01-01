# واجهة التطبيق الموحَّدة `/api/app/v1/`

> مولَّد آلياً بالأمر `python manage.py gen_api_docs` — لا تعدّله يدوياً. التوثيق التفاعلي: `/api/docs/` (للمدير).

## الاستخدام

1. `POST /api/app/v1/auth/login/` بـ `{"username","password"}` ⇒ `{"ok":true,"token":"…","user":{role,capabilities,…}}`.
2. كل طلب بعدها بترويسة `Authorization: Bearer <token>`. التوكن صالح 30 يوماً ويسقط بتغيير كلمة المرور أو تعطيل الحساب.
3. `GET /me/` يعيد الدور والقدرات و`features` (التبويبات المقترحة)؛ **ابنِ واجهة التطبيق من `capabilities` لا من اسم الدور**، فالدور قد يتغيّر دون إعادة دخول.
4. الردّ دائماً `{"ok":true,…}` أو `{"ok":false,"error":"نص عربي"}` مع رمز HTTP (400 بيانات، 401 توكن، 403 صلاحية/نطاق، 404، 409 تعارض، 429 كثرة محاولات).
5. التواريخ `YYYY-MM-DD`، وسنة الميلاد رقم. ملفات التصدير تُرجع CSV/PDF مع `Content-Disposition`.

6. ملاحظات الطلاب: تفاصيل الحقول والصلاحيات في [`STUDENT_NOTES_API.md`](STUDENT_NOTES_API.md).

## الأدوار

| الدور | المعرّف | ما يستطيعه |
|---|---|---|
| إداري ومطوّر | `developer` | كل شيء، وحده يدير حسابات الأساتذة وأدوات المطوّر والنسخ الاحتياطي |
| إداري | `admin` | يدير الطلاب والحلقات والأساتذة والدورات والمشاهدين والمساعد الإحصائي وواتساب؛ بلا مطوّر ولا حسابات الأساتذة |
| أستاذ | `teacher` | حلقاته ودوراته فقط: حضور وتسميع وإحصاءات وغائبون؛ يطّلع على السبر |
| أستاذ (يضيف السبر) | `teacher_sabr` | كالأستاذ + يضيف السبر ويعدّله لطلاب حلقاته (دون حذف) |
| مشاهد | `viewer` | إحصاءات وسبر (إضافة وتعديل) لكل الطلاب |

## مصفوفة القدرات

| القدرة | الوصف | إداري ومطوّر | إداري | أستاذ | أستاذ (يضيف السبر) | مشاهد |
|---|---|:-:|:-:|:-:|:-:|:-:|
| `circles.read` | عرض الحلقات وطلابها وحضور اليوم | ✅ | ✅ | ✅ | ✅ | — |
| `attendance.write` | تسجيل حضور الطلاب والأستاذ | ✅ | ✅ | ✅ | ✅ | — |
| `students.read` | البحث عن الطلاب وعرض ملف الطالب | ✅ | ✅ | ✅ | ✅ | ✅ |
| `student_notes.read` | عرض ملاحظات الطلاب ضمن النطاق | ✅ | ✅ | ✅ | ✅ | — |
| `student_notes.write` | إضافة ملاحظات الطلاب وتعديل وحذف المسموح منها | ✅ | ✅ | ✅ | ✅ | — |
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
| `courses.attendance` | تسجيل حضور الدورات (طلابها وأساتذتها) | ✅ | ✅ | ✅ | ✅ | — |
| `teachers.read` | عرض الأساتذة | ✅ | ✅ | ✅ | ✅ | — |
| `students.manage` | إضافة الطلاب وفصلهم وإعادتهم ونقلهم وقائمة الانتظار | ✅ | ✅ | — | — | — |
| `circles.manage` | إضافة الحلقات وتعديلها وحذفها وترتيبها وربط الأساتذة بها | ✅ | ✅ | — | — | — |
| `teachers.manage` | إضافة الأساتذة وتعديلهم وحذفهم | ✅ | ✅ | — | — | — |
| `courses.manage` | إدارة الدورات | ✅ | ✅ | — | — | — |
| `assistant.use` | المساعد الإحصائي | ✅ | ✅ | — | — | — |
| `phones.manage` | صفحة أرقام الطلاب ومجموعات واتساب وفحص العضوية | ✅ | ✅ | — | — | — |
| `viewers.manage` | إنشاء حسابات المشاهدين وحذفها | ✅ | ✅ | — | — | — |
| `teachers.attendance` | تفقّد الأساتذة غير المرتبطين بحلقة (التفقد العام) | ✅ | ✅ | — | — | — |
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
| POST | `/api/app/v1/absentees/update/` | `attendance.write` | تعديل حالة طالب من قائمة الغائبين |

### الطلاب

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/students/{student_id}/daily-report/` | `students.read` | تقرير الإنجاز اليومي: الحضور والتسميع والسبر |
| GET | `/api/app/v1/students/{student_id}/daily-report.png` | `students.read` | صورة تقرير الإنجاز اليومي (PNG) |
| GET | `/api/app/v1/phone-relations/` | أي حساب | خيارات صلة القرابة لأرقام الطلاب |
| GET | `/api/app/v1/students/` | `students.read` | بحث وقائمة الطلاب |
| GET | `/api/app/v1/students/{student_id}/` | `students.read` | ملف الطالب: حضوره ونسبه وتسميعه وسبره |
| POST | `/api/app/v1/students/{student_id}/update/` | `students.edit` | تعديل بيانات الطالب |
| GET | `/api/app/v1/students/{student_id}/phones/` | `students.contacts` | أرقام الطالب كلها بترتيب أولوياتها (الأساسي والاحتياطي والإضافية) |
| POST | `/api/app/v1/students/{student_id}/phones/preview/` | `students.edit` | معاينة تغيير في أرقام الطالب (إضافة/تعديل/حذف/ترتيب) — لا يُحفظ شيء |
| POST | `/api/app/v1/students/{student_id}/phones/confirm/` | `students.edit` | تأكيد تغيير أرقام عُرضت معاينته ⇒ حفظ + إشعار تلغرام |
| POST | `/api/app/v1/students/phones/import/` | `phones.manage` | استيراد أرقام الطلاب من ملف Excel (الصادر من صفحة أرقام الطلاب) |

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
| GET | `/api/app/v1/teachers/` | `teachers.read` | الأساتذة (الأستاذ يرى نفسه فقط) |
| GET | `/api/app/v1/teachers/daily/` | `teachers.attendance` | الأساتذة غير المرتبطين بحلقة/دورة وتفقّد يوم |
| POST | `/api/app/v1/teachers/daily/save/` | `teachers.attendance` | حفظ تفقّد أستاذ (يُزامَن مع حلقاته ودوراته إن وُجدت) |
| GET | `/api/app/v1/teachers/{teacher_id}/profile/` | `teachers.read` | ملف أستاذ: حضوره من كل المصادر (الأستاذ يرى ملفه فقط) |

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
| POST | `/api/app/v1/assistant/ask/` | `assistant.use` | سؤال بالعربية ⇒ جدول أو رقم أو رسم أو جواب نصي (أو سؤال توضيح) |
| POST | `/api/app/v1/assistant/run/` | `assistant.use` | تنفيذ مواصفة جاهزة (البناء اليدوي أو إعادة تشغيل من السجلّ) بلا ذكاء اصطناعي |
| GET | `/api/app/v1/assistant/entities/` | `assistant.use` | كتالوج الكيانات والحقول والفترات التي يفهمها المساعد |
| GET | `/api/app/v1/assistant/failures/` | `assistant.use` | الأسئلة التي لم يُجِب عنها المساعد (آخر 90 يوماً) مرتّبة بالتكرار |
| GET | `/api/app/v1/assistant/meta/` | `assistant.use` | حقول الفلاتر والعمليات والمقاييس المتاحة للبناء اليدوي |

### الحسابات (المطوّر)

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/accounts/teachers/` | `accounts.manage` | حسابات الأساتذة وصلاحياتهم |
| POST | `/api/app/v1/accounts/teachers/{account_id}/sabr/` | `accounts.manage` | منح/سحب صلاحية إضافة السبر لأستاذ |
| POST | `/api/app/v1/accounts/teachers/{account_id}/active/` | `accounts.manage` | تفعيل/تعطيل حساب أستاذ |
| POST | `/api/app/v1/accounts/teachers/{account_id}/password/` | `accounts.manage` | تغيير كلمة مرور حساب أستاذ |
| GET | `/api/app/v1/accounts/teachers/options/` | `accounts.manage` | خيارات الربط: حسابات حرّة وأساتذة بلا حساب |
| POST | `/api/app/v1/accounts/teachers/create/` | `accounts.manage` | إنشاء حساب أستاذ وربطه به |
| POST | `/api/app/v1/accounts/teachers/link/` | `accounts.manage` | ربط حساب موجود بأستاذ |
| POST | `/api/app/v1/accounts/teachers/{account_id}/unlink/` | `accounts.manage` | فكّ ربط حساب أستاذ (يبقى الحساب بلا وصول حتى يُربط من جديد) |

### المطوّر

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/developer/schema/` | `developer.tools` | حالة الترحيلات والمخطط |
| POST | `/api/app/v1/developer/migrate/` | `developer.tools` | تطبيق الترحيلات المعلّقة |
| POST | `/api/app/v1/developer/cache/refresh/` | `developer.tools` | تحديث الكاش |
| POST | `/api/app/v1/developer/ai/save/` | `developer.tools` | حفظ إعدادات المساعد (البرومت) |
| POST | `/api/app/v1/developer/ai/test/` | `developer.tools` | اختبار اتصال الذكاء الاصطناعي |
| POST | `/api/app/v1/developer/backup/telegram/` | `backup.send` | إرسال نسخة احتياطية إلى تلغرام |
| POST | `/api/app/v1/developer/import/excel/` | `developer.tools` | استيراد نسخة Excel كاملة (الصادرة عن النظام) بوضع دمج أو استبدال |
| GET | `/api/app/v1/developer/sqlite/export/` | `developer.tools` | تنزيل نسخة SQLite كاملة من كل البيانات (ملف .sqlite3) |
| POST | `/api/app/v1/developer/sqlite/import/` | `developer.tools` | استيراد ملف SQLite باستبدال الجداول الموجودة فيه (ذرّياً) |

### الدورات

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/courses/` | `courses.read` | الدورات وبطاقاتها (عدد الطلاب ونسبة حضور اليوم وحالة التسجيل) |
| GET | `/api/app/v1/courses/{course_id}/` | `courses.read` | دورة: طلابها وحالة حضور يوم وأساتذتها |
| POST | `/api/app/v1/courses/{course_id}/attendance/` | `courses.attendance` | حفظ حضور طالب أو أستاذ في دورة |
| POST | `/api/app/v1/courses/{course_id}/update/` | `courses.manage` | تعديل دورة (ما لم يُرسل يبقى كما هو) |
| POST | `/api/app/v1/courses/{course_id}/delete/` | `courses.manage` | حذف دورة وسجلات حضورها |

### الحسابات

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/accounts/viewers/` | `viewers.manage` | حسابات المشاهدين |
| POST | `/api/app/v1/accounts/viewers/create/` | `viewers.manage` | إنشاء حساب مشاهد (إحصائيات وسبر) |
| POST | `/api/app/v1/accounts/viewers/{user_id}/delete/` | `viewers.manage` | حذف حساب مشاهد |

### واتساب

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/whatsapp/groups/` | `phones.manage` | روابط المجموعات: العامة وحلقاتها |
| POST | `/api/app/v1/whatsapp/groups/general/` | `phones.manage` | حفظ رابط المجموعة العامة (يُتحقق من صيغته) |
| POST | `/api/app/v1/whatsapp/groups/check/` | `phones.manage` | فحص عضوية مجموعة (أو كل المجموعات) عبر WAHA مع سبب الفشل بدقة إن تعذّر |
| GET | `/api/app/v1/whatsapp/groups/status/` | `phones.manage` | حالة عضوية كل طالب في مجموعة حلقته والعامة (من آخر فحص) |
| POST | `/api/app/v1/whatsapp/absent/preview/` | `phones.manage` | معاينة رسائل الغياب: من سيُرسَل إليه وبأي نص — لا يُرسل شيء |
| POST | `/api/app/v1/whatsapp/absent/confirm/` | `phones.manage` | تأكيد المستلمين وبدء الإرسال الفعلي (خيط خلفي، رسالة واحدة في كل مرة) |

### التصدير

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/exports/attendance.csv` | `circles.read` | تصدير حضور يوم (CSV) لكل الحلقات أو حلقة |
| GET | `/api/app/v1/exports/course-attendance.csv` | `courses.read` | تصدير حضور دورة (CSV) |
| GET | `/api/app/v1/exports/stats.pdf` | `stats.read` | تقرير الإحصائيات (PDF) بنفس فلاتر صفحة الإحصائيات |

### ملاحظات الطلاب

| الطريقة | المسار | القدرة | الوصف |
|---|---|---|---|
| GET | `/api/app/v1/student-notes/` | `student_notes.read` | ملاحظات الطلاب من الأحدث إضافةً |
| POST | `/api/app/v1/student-notes/add/` | `student_notes.write` | إضافة ملاحظة لطالب |
| POST | `/api/app/v1/student-notes/{note_id}/update/` | `student_notes.write` | تعديل ملاحظة |
| POST | `/api/app/v1/student-notes/{note_id}/delete/` | `student_notes.write` | حذف ملاحظة |
