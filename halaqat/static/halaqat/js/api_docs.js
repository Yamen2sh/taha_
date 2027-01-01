/* Swagger is served locally; the session API requires Django's CSRF cookie. */
(() => {
  const root = document.getElementById('swagger-ui');
  const csrf = () => {
    const item = document.cookie.split('; ').find(part => part.startsWith('csrftoken='));
    return item ? decodeURIComponent(item.slice('csrftoken='.length)) : '';
  };
  window.ui = SwaggerUIBundle({
    url: root.dataset.schemaUrl,
    dom_id: '#swagger-ui',
    deepLinking: true,
    validatorUrl: null, // لا نرسل مخطط الموقع لخدمة خارجية
    persistAuthorization: false,
    requestInterceptor: request => {
      const url = new URL(request.url, window.location.href);
      if (url.origin === window.location.origin && !/^(GET|HEAD|OPTIONS|TRACE)$/i.test(request.method)) {
        const token = csrf();
        if (token) request.headers['X-CSRFToken'] = token;
      }
      return request;
    },
  });
})();
