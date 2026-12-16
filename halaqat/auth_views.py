from django.contrib.auth import views as auth_views

from . import throttle


class LoginView(auth_views.LoginView):
    def post(self, request, *args, **kwargs):
        username = request.POST.get('username', '')
        if throttle.blocked(request, username):
            form = self.get_form()
            form.cleaned_data = {}
            form.add_error(None, throttle.MESSAGE)
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        throttle.succeeded(self.request, form.cleaned_data.get('username'))
        return super().form_valid(form)

    def form_invalid(self, form):
        throttle.failed(self.request, self.request.POST.get('username', ''))
        return super().form_invalid(form)
