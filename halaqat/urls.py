from django.contrib.auth import views as auth_views
from django.urls import include, path
from . import api_docs, app_api, broadcast, group_views, note_views, student_tools, teacher_api, views
from .auth_views import LoginView

urlpatterns = [
    path('', LoginView.as_view(template_name='registration/login.html', redirect_authenticated_user=True), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),

    path('home/', views.home, name='home'),
    path('sw.js', views.service_worker, name='service_worker'),
    path('help/', views.help_page, name='help_page'),
    path('circles/', views.circles_list, name='circles_list'),
    path('circles/<int:circle_id>/', views.circle_detail, name='circle_detail'),
    path('circles/<int:circle_id>/attendance/save/', views.save_attendance, name='save_attendance'),
    path('circles/<int:pk>/edit/', views.edit_circle, name='edit_circle'),
    path('circles/<int:pk>/delete/', views.delete_circle, name='delete_circle'),
    path('students/<int:pk>/edit/', views.edit_student, name='edit_student'),
    path('students/<int:pk>/contacts/', views.student_contacts, name='student_contacts'),
    path('students/<int:pk>/delete/', views.delete_student, name='delete_student'),
    path('students/<int:student_id>/phones.json', student_tools.phones, name='student_phones_json'),
    path('students/<int:student_id>/daily-report/', student_tools.daily_report_image, name='student_daily_report'),
    path('admin-panel/', views.admin_panel, name='admin_panel'),
    path('admin-panel/viewers/<int:pk>/delete/', views.delete_viewer, name='delete_viewer'),
    path('absentees/', views.absentees_list, name='absentees_list'),
    path('export/attendance/', views.export_attendance_csv, name='export_attendance_csv'),
    path('search-students/', views.search_students, name='search_students'),
    path('students/index.json', views.students_index, name='students_index'),

    path('courses/', views.courses_list, name='courses_list'),
    path('courses/<int:course_id>/', views.course_detail, name='course_detail'),
    path('courses/<int:course_id>/attendance/save/', views.save_course_attendance, name='save_course_attendance'),
    path('courses/<int:pk>/edit/', views.edit_course, name='edit_course'),
    path('courses/<int:pk>/delete/', views.delete_course, name='delete_course'),
    path('export/course-attendance/', views.export_course_attendance_csv, name='export_course_attendance_csv'),

    path('teachers/', views.teachers_list, name='teachers_list'),
    path('teachers/attendance/save/', views.save_teacher_attendance_general, name='save_teacher_attendance_general'),
    path('teachers/<int:pk>/delete/', views.delete_teacher, name='delete_teacher'),

    path('students/<int:student_id>/profile/', views.student_profile, name='student_profile'),
    path('teachers/<int:teacher_id>/profile/', views.teacher_profile, name='teacher_profile'),

    # ── نسخة احتياطية فورية: يُولِّد Excel ويرسله تلغرام فوراً ──
    path('send-telegram-backup/', views.send_all_data_telegram, name='send_all_data_telegram'),

    # ── ترحيل البيانات من SQLite إلى PostgreSQL ──
    path('migrate-db/', views.migrate_sqlite_to_postgres, name='migrate_sqlite_to_postgres'),

    # ── إحصائيات الطالب السريعة (آخر 4 أسابيع) ──
    path('students/<int:student_id>/quick-stats/', views.student_quick_stats, name='student_quick_stats'),

    # ── السبر ──
    path('sabr/', views.sabr_page, name='sabr_page'),
    path('sabr/student/<int:student_id>/', views.sabr_student_info, name='sabr_student_info'),
    path('sabr/student/<int:student_id>/add/', views.sabr_add, name='sabr_add'),
    path('sabr/<int:sabr_id>/update/', views.sabr_update, name='sabr_update'),
    path('sabr/<int:sabr_id>/delete/', views.sabr_delete, name='sabr_delete'),

    # ── الإحصائيات ──
    path('stats/', views.stats_page, name='stats_page'),
    path('stats/pdf/', views.export_stats_pdf, name='export_stats_pdf'),

    # ── صفحة المطور ──
    path('developer/', views.developer_page, name='developer_page'),
    path('developer/cache/refresh/', views.developer_cache_refresh, name='developer_cache_refresh'),
    path('developer/ai/save/', views.developer_ai_save, name='developer_ai_save'),
    path('developer/ai/test/', views.developer_ai_test, name='developer_ai_test'),
    path('developer/ai/models/', views.developer_ai_models, name='developer_ai_models'),
    path('developer/sqlite/export/', views.developer_sqlite_export, name='developer_sqlite_export'),
    path('developer/sqlite/import/', views.developer_sqlite_import, name='developer_sqlite_import'),
    path('developer/fill-defaults/', views.developer_fill_defaults, name='developer_fill_defaults'),
    path('developer/migrate/', views.developer_run_migrations, name='developer_run_migrations'),
    path('developer/migrate/repair/', views.developer_repair_migrations, name='developer_repair_migrations'),

    # ── فرز الطلاب بالسحب والإفلات (لوحة التحكم) ──
    path('admin-panel/sort-students/', views.sort_students_page, name='sort_students'),
    path('admin-panel/sort-students/move/', views.sort_students_move, name='sort_students_move'),
    path('admin-panel/sort-students/add/', views.sort_students_add, name='sort_students_add'),
    path('admin-panel/sort-students/teacher-move/', views.sort_students_teacher_move, name='sort_students_teacher_move'),
    path('admin-panel/sort-students/delete/', views.sort_students_delete, name='sort_students_delete'),
    path('admin-panel/sort-students/circle-info/', views.sort_students_circle_delete_info, name='sort_students_circle_info'),
    # تصدير لوحة الفرز: ورقة كامل الحلقات (PDF) وجدول Excel
    path('admin-panel/sort-students/export/<str:fmt>/', views.sort_students_export, name='sort_students_export'),
    # ترتيب الحلقات بالسحب والإفلات (display_order)
    path('admin-panel/circles-order/', views.circles_order_page, name='circles_order'),
    path('admin-panel/circles-order/save/', views.circles_reorder, name='circles_reorder'),

    # ── المفصولون: سجلات محفوظة يمكن إعادتها إلى حلقة ──
    path('admin-panel/withdrawn/', views.withdrawn_students_page, name='withdrawn_students'),
    path('admin-panel/withdrawn/reinstate/', views.withdrawn_student_reinstate, name='withdrawn_student_reinstate'),
    # ── قائمة الانتظار: تسجيل بلا حلقة (لا حضور ولا غياب) ثم الإسناد لاحقاً ──
    path('admin-panel/waiting/add/', views.waiting_student_add, name='waiting_student_add'),
    path('admin-panel/waiting/move/', views.waiting_student_move, name='waiting_student_move'),

    # ── أرقام الطلاب: جهات اتصال + استيراد/تصدير Excel ──
    path('admin-panel/phones/', views.phones_page, name='phones_page'),
    path('student-notes/add/', note_views.add, name='student_note_add'),
    path('student-notes/<int:note_id>/update/', note_views.update, name='student_note_update'),
    path('student-notes/<int:note_id>/delete/', note_views.delete, name='student_note_delete'),

    path('admin-panel/whatsapp/group/', broadcast.preview, name='whatsapp_group_preview'),
    path('admin-panel/whatsapp/group/send/', broadcast.confirm, name='whatsapp_group_confirm'),
    path('admin-panel/phones/groups/', group_views.group_settings, name='whatsapp_group_settings'),
    path('admin-panel/phones/groups/refresh/', group_views.group_refresh, name='whatsapp_group_refresh'),
    path('admin-panel/phones/export/<str:fmt>/', views.phones_export, name='phones_export'),
    path('admin-panel/phones/template/', views.phones_template, name='phones_template'),

    # ── ربط حسابات الأساتذة: كل أستاذ يرى حلقاته فقط ──
    path('admin-panel/teacher-accounts/', views.teacher_accounts_page, name='teacher_accounts'),

    # ── ربط كل أستاذ بحلقته (ويسمح بربط مؤقت ليوم واحد) ──
    path('admin-panel/teacher-links/', views.teacher_links_page, name='teacher_links'),
    path('admin-panel/teacher-links/set/', views.teacher_link_set, name='teacher_link_set'),

    # ── التسميع (القرآن الكريم) حلقةً حلقة ──
    # ── المساعد الإحصائي (ذكاء اصطناعي) ──
    path('stats/assistant/', views.stats_assistant_page, name='stats_assistant'),
    path('stats/assistant/ask/', views.stats_assistant_ask, name='stats_assistant_ask'),
    path('stats/assistant/run/', views.stats_assistant_run, name='stats_assistant_run'),
    path('stats/assistant/export/<str:fmt>/', views.stats_assistant_export, name='stats_assistant_export'),
    path('stats/assistant/failures/', views.stats_assistant_failures, name='stats_assistant_failures'),

    path('recitation/', views.recitation_page, name='recitation_page'),
    path('recitation/student/<int:student_id>/', views.recitation_student_info, name='recitation_student_info'),
    path('recitation/student/<int:student_id>/add/', views.recitation_add, name='recitation_add'),
    path('recitation/<int:rec_id>/update/', views.recitation_update, name='recitation_update'),
    path('recitation/<int:rec_id>/delete/', views.recitation_delete, name='recitation_delete'),

    path('api/docs/', api_docs.swagger_ui, name='swagger_ui'),
    path('api/docs/openapi.json', api_docs.openapi_schema, name='openapi_schema'),

    # ── واجهة REST للأستاذ (تطبيق مستقل: صفحة الحلقة + إحصاءاته) ──
    path('api/v1/teacher/', include('halaqat.api.urls')),
    # الواجهة الموحَّدة لكل الأدوار (تطبيق Flutter الجديد): الأدوار والقدرات من halaqat/permissions.py
    path('api/app/v1/', include(app_api.urlpatterns)),

    # ── واجهة تطبيق الأساتذة (Flutter) — عقد JSON خاص بالتطبيق ──
    path('api/teacher-app/login/', teacher_api.login, name='teacher_app_login'),
    path('api/teacher-app/ping/', teacher_api.ping, name='teacher_app_ping'),
    path('api/teacher-app/circle/students/', teacher_api.circle_students, name='teacher_app_students'),
    path('api/teacher-app/circle/attendance/', teacher_api.circle_attendance, name='teacher_app_attendance'),
    path('api/teacher-app/circle/stats/', teacher_api.circle_stats, name='teacher_app_stats'),
    path('api/teacher-app/recitations/add/', teacher_api.recitation_add, name='teacher_app_recitation_add'),
    path('api/teacher-app/recitations/update/', teacher_api.recitation_update, name='teacher_app_recitation_update'),
    path('api/teacher-app/recitations/delete/', teacher_api.recitation_delete, name='teacher_app_recitation_delete'),
    path('api/teacher-app/student-recitations/', teacher_api.student_recitations, name='teacher_app_student_recitations'),
]
