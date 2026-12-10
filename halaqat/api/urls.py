"""مسارات واجهة الأستاذ — تُركَّب تحت /api/v1/teacher/."""
from django.urls import path

from . import views

app_name = 'teacher_api'

urlpatterns = [
    # صفحة الحلقة
    path('circles/', views.CircleAPIView.as_view(), name='circles'),
    path('circles/<int:circle_id>/', views.CircleAPIView.as_view(), name='circle_detail'),
    path('circles/<int:circle_id>/attendance/', views.CircleAPIView.as_view(),
         name='circle_attendance'),

    # الإحصاءات الخاصة بالأستاذ
    path('stats/', views.StatsAPIView.as_view(), name='stats'),
    path('stats/meta/', views.StatsAPIView.as_view(), {'part': 'meta'}, name='stats_meta'),
]
