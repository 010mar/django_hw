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
BLOCK_MATH_PATTERN = re.compile(
    r'(?m)^[ \t]*\$[ \t]*\r?\n(.*?)\r?\n[ \t]*\$[ \t]*\\?[ \t]*$',
    re.DOTALL,
)
MATH_PATTERN = re.compile(
    r'\$\$.*?\$\$'
    r'|(?<!\\)\$(?!\$)[^$\n]+?\$(?!\$)'
    r'|\\\(.*?\\\)'
    r'|\\\[.*?\\\]',
    re.DOTALL,
)
TRAILING_BACKSLASH_PATTERN = re.compile(r'\\[ \t]*(?=\r?\n)')
SPACE_BEFORE_PUNCT_PATTERN = re.compile(r'(\$[^$\n]+\$)[ \t]+([,.;:])')
TABLE_CELL_PATTERN = re.compile(
    r'<(?P<tag>td|th)(?P<attrs>(?:\s[^>]*)?)>(?P<content>.*?)</(?P=tag)>',
    re.DOTALL | re.IGNORECASE,
)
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


def _normalize_block_math(value):
    value = value.replace('\r\n', '\n').replace('\r', '\n')

    def replace(match):
        lines = [
            line.strip()
            for line in match.group(1).splitlines()
            if line.strip()
        ]
        return '$$' + ' \\\\ '.join(lines) + '$$'

    value = BLOCK_MATH_PATTERN.sub(replace, value)
    return SPACE_BEFORE_PUNCT_PATTERN.sub(r'\1\2', value)


def _normalize_table_cells(html):
    def replace(match):
        content = match.group('content')
        if '<' in content:
            return match.group(0)
        content = content.replace('\xa0', ' ').replace('&nbsp;', ' ')
        content = ' '.join(content.split())
        return (
            f'<{match.group("tag")}{match.group("attrs")}>'
            f'{content}'
            f'</{match.group("tag")}>'
        )

    return TABLE_CELL_PATTERN.sub(replace, html)


def _normalize_f_headers(html):
    def replace(match):
        if match.group('tag').lower() != 'th':
            return match.group(0)
        content = match.group('content')
        if 'F' in content and '\\phantom' in content:
            return (
                f'<{match.group("tag")}{match.group("attrs")}>'
                f'F'
                f'</{match.group("tag")}>'
            )
        return match.group(0)

    return TABLE_CELL_PATTERN.sub(replace, html)


def _protect_math(value):
    tokens = []

    def replace(match):
        tokens.append(match.group(0))
        return f'@@MATH{len(tokens) - 1}@@'

    return MATH_PATTERN.sub(replace, value), tokens


@register.filter
def render_task_body(value, task=None):
    if not value:
        return ''
    value = _normalize_block_math(value)
    value, math_tokens = _protect_math(value)
    value = TRAILING_BACKSLASH_PATTERN.sub('', value)
    html = markdown.markdown(
        value,
        extensions=MARKDOWN_EXTENSIONS,
        output_format='html5',
    )
    for index, math in enumerate(math_tokens):
        html = html.replace(
            f'@@MATH{index}@@',
            conditional_escape(math),
        )
    html = _normalize_table_cells(html)
    html = _normalize_f_headers(html)
    if (
        task is not None
        and getattr(task, 'topic', None) is not None
        and task.topic.order == 2
    ):
        html = re.sub(
            r'<table(?![^>]*\bclass=)',
            '<table class="truth-table f-table"',
            html,
            count=1,
        )
        html = re.sub(
            r'<table(?![^>]*\bclass=)',
            '<table class="f-table"',
            html,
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
