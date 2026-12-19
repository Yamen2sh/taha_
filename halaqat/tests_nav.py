"""التنقّل: شريط أساسي للأعمال اليومية + «المزيد» مجمَّعاً، بحسب نوع الحساب."""
from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from . import roles
from .models import Circle, Teacher, TeacherAccount


def keys(items):
    return [i['key'] for i in items]


class NavigationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('adm', 'a@a.a', 'pw')

    def ctx(self, user):
        self.client.force_login(user)
        r = self.client.get(reverse('home'))
        self.assertEqual(r.status_code, 200)
        return r.context, r.content.decode()

    def test_admin_main_bar_and_groups(self):
        ctx, html = self.ctx(self.admin)
        self.assertEqual(keys(ctx['nav_main']), ['home', 'recitation', 'absentees', 'sabr', 'stats'])
        self.assertEqual([i['label'] for i in ctx['nav_main']],
                         ['الرئيسية', 'التسميع', 'الغائبون', 'السبر', 'الإحصائيات'])
        titles = [g['title'] for g in ctx['nav_groups']]
        self.assertEqual(titles, ['الطلاب والأساتذة', 'الأنشطة', 'الإدارة', 'المطوّر', 'مساعدة'])
        dev = next(g for g in ctx['nav_groups'] if g['title'] == 'المطوّر')
        self.assertEqual(keys(dev['items']), ['developer', 'api_docs'])
        self.assertIn('☰ المزيد', html)
        self.assertNotIn('كل الصفحات', html)                    # لا تكرار للشريط الأساسي داخل القائمة

    def test_no_item_is_listed_twice(self):
        ctx, _ = self.ctx(self.admin)
        every = [i['url'] for i in ctx['nav_main']] + [i['url'] for g in ctx['nav_groups'] for i in g['items']]
        self.assertEqual(len(every), len(set(every)))

    def test_every_nav_link_opens_for_admin(self):
        ctx, _ = self.ctx(self.admin)
        urls = [i['url'] for i in ctx['nav_main']] + [i['url'] for g in ctx['nav_groups'] for i in g['items']]
        for url in urls:
            r = self.client.get(url, follow=True)
            self.assertEqual(r.status_code, 200, url)

    def test_viewer_sees_only_stats_sabr_and_help(self):
        g, _ = Group.objects.get_or_create(name=roles.VIEWER_GROUP)
        v = User.objects.create_user('view', password='pw')
        v.groups.add(g)
        self.client.force_login(v)
        r = self.client.get(reverse('stats_page'))
        self.assertEqual(keys(r.context['nav_main']), ['stats', 'sabr'])
        self.assertEqual(keys(r.context['nav_more']), ['help'])

    def test_teacher_has_no_developer_or_admin_entries_and_gets_my_profile(self):
        t = Teacher.objects.create(name='أستاذ')
        Circle.objects.create(name='ح', teacher=t)
        u = User.objects.create_user('tch', password='pw')
        u.groups.add(Group.objects.get_or_create(name=roles.TEACHER_GROUP)[0])
        TeacherAccount.objects.create(user=u, teacher=t)
        ctx, _ = self.ctx(u)
        every = keys(ctx['nav_more']) + keys(ctx['nav_main'])
        self.assertNotIn('developer', every)
        self.assertNotIn('admin', every)
        self.assertEqual(ctx['nav_groups'][0]['title'], 'حسابي')
        for url in [i['url'] for i in ctx['nav_main']]:             # كل تبويب يظهر له مسموح فعلاً
            self.assertEqual(self.client.get(url, follow=True).status_code, 200, url)

    def test_active_tab_is_marked(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse('recitation_page')).content.decode()
        self.assertRegex(html, r'class="active"[^>]*><span class="ic">🎙</span> التسميع')

    def test_subtab_groups_declared_on_admin_and_developer_pages(self):
        self.client.force_login(self.admin)
        for name, groups in (('admin_panel', 'إضافة|الإدارة اليومية|الفرز والربط|الحسابات|التواصل'),
                             ('developer_page', 'النظام|البيانات والنسخ|الذكاء الاصطناعي')):
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn(f'data-subtabs data-groups="{groups}"', html)
            panes = html.count('class="subpane"')
            self.assertEqual(html.count('class="subpane" data-tab='), panes)
            self.assertEqual(panes, html.count('" data-group="'), name)       # كل تبويب له مجموعة
