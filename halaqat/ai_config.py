"""
تفكيك «رابط الـ API» الواحد إلى (العنوان الأساسي، النموذج، المفتاح).

الغاية: أن يكفي لتشغيل المساعد الإحصائي متغيّر واحد AI_API_URL، بالصيغة التي تنسخها من مزوّدك، مثل:
  Gemini : https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent?key=AIza…
           أو  https://generativelanguage.googleapis.com/v1beta?key=AIza…   (والنموذج الافتراضي يُختار تلقائياً)
  OpenAI-متوافق : https://api.groq.com/openai/v1/chat/completions   (المفتاح من OPENAI_API_KEY أو AI_API_KEY)
  Anthropic     : https://api.anthropic.com/v1/messages            (المفتاح من ANTHROPIC_API_KEY أو AI_API_KEY)

لا يعتمد على Django حتى يُستورد من settings.py بأمان.
"""
from urllib.parse import parse_qs, urlsplit

_ENDPOINT_TAILS = ('/chat/completions', '/messages', '/responses')
_KEY_PARAMS = ('key', 'api_key', 'apikey')


def parse_ai_url(url):
    """يعيد (base_url, model, key) — أي جزء غير موجود في الرابط يُعاد فارغاً."""
    url = (url or '').strip()
    if not url:
        return '', '', ''
    parts = urlsplit(url if '://' in url else 'https://' + url)
    if not parts.netloc:
        return '', '', ''
    query = parse_qs(parts.query)
    key = next((query[k][0].strip() for k in _KEY_PARAMS if query.get(k) and query[k][0].strip()), '')

    path = parts.path.rstrip('/')
    model = ''
    low = path.lower()
    marker = low.find('/models/')
    if marker != -1:                                   # …/models/<model>[:generateContent]
        tail = path[marker + len('/models/'):]
        model = tail.split(':')[0].split('/')[0].strip()
        path = path[:marker]
    elif low.endswith('/models'):
        path = path[: -len('/models')]
    for tail in _ENDPOINT_TAILS:                       # …/chat/completions أو …/messages
        if path.lower().endswith(tail):
            path = path[: -len(tail)]
            break
    base = f'{parts.scheme}://{parts.netloc}{path}'.rstrip('/')
    return base, model, key
