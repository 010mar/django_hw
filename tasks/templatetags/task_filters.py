import re

import bleach
import markdown
from django import template
from django.template.defaultfilters import linebreaksbr
from django.utils.html import conditional_escape
from django.utils.safestring import mark_safe

from tasks.models import IMAGE_TOKEN_PATTERN

register = template.Library()

BR_TAG_PATTERN = re.compile(r'&lt;br\s*/?&gt;', re.IGNORECASE)
MARKDOWN_EXTENSIONS = ('tables', 'fenced_code', 'nl2br', 'sane_lists')
ALLOWED_TAGS = {
    'a', 'b', 'blockquote', 'br', 'code', 'del', 'div', 'em', 'h1', 'h2',
    'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'li', 'ol', 'p', 'pre',
    'span', 'strong', 'sub', 'sup', 'table', 'tbody', 'td', 'th', 'thead',
    'tr', 'u', 'ul',
}
ALLOWED_ATTRIBUTES = {
    '*': ['class'],
    'a': ['href', 'rel', 'target', 'title'],
    'img': ['alt', 'height', 'src', 'title', 'width'],
    'td': ['align', 'colspan', 'rowspan'],
    'th': ['align', 'colspan', 'rowspan'],
}
ALLOWED_PROTOCOLS = ('http', 'https', 'mailto')


@register.filter
def render_block_text(value):
    if not value:
        return ''
    text = linebreaksbr(conditional_escape(value))
    text = BR_TAG_PATTERN.sub('<br>', str(text))
    return mark_safe(text)


@register.filter
def render_task_body(value, task=None):
    if not value:
        return ''
    html = markdown.markdown(
        value,
        extensions=MARKDOWN_EXTENSIONS,
        output_format='html5',
    )
    images = {}
    if task is not None:
        images = {
            str(image.token): image
            for image in task.inline_images.all()
        }

    def replace(match):
        if task is None:
            return ''
        image = images.get(match.group(1))
        if image is None:
            return ''
        return (
            f'<img src="{conditional_escape(image.image_url)}" '
            'alt="Изображение к условию" class="img-fluid rounded my-2 d-block">'
        )

    html = IMAGE_TOKEN_PATTERN.sub(replace, html)
    html = bleach.clean(
        html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        protocols=ALLOWED_PROTOCOLS,
        strip=True,
    )
    return mark_safe(html)
