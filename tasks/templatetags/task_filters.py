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
CODE_PATTERN = re.compile(r'<code>(.*?)</code>', re.DOTALL)
CYRILLIC_TEXT_PATTERN = re.compile(r'[А-Яа-яЁё0-9\s,;:.\-—«»]+')
SHORT_CODE_PATTERN = re.compile(r'[A-Za-zА-Яа-яЁё0-9!?+\-*/=<>]{1,3}')
TEXTBF_PATTERN = re.compile(r'\\textbf\{([^{}]*)\}', re.DOTALL)
STRONG_PATTERN = re.compile(r'<strong>(.*?)</strong>', re.DOTALL)
PRE_CODE_PATTERN = re.compile(r'<pre><code[^>]*>(.*?)</code></pre>', re.DOTALL)
TURTLE_COMMAND_PATTERN = re.compile(
    r'Повтори|Вперёд|Вперед|Назад|Направо|Налево',
)
TURTLE_NUMBER_PATTERN = re.compile(
    r'(?:Вперёд|Вперед|Назад|Направо|Налево)\s+\d',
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


def _normalize_cyrillic_code(html):
    def replace(match):
        content = match.group(1)
        if (
            re.search(r'[А-Яа-яЁё]', content)
            and CYRILLIC_TEXT_PATTERN.fullmatch(content)
        ) or SHORT_CODE_PATTERN.fullmatch(content):
            return content
        return match.group(0)

    return CODE_PATTERN.sub(replace, html)


def _normalize_cyrillic_math_token(token):
    if token.startswith('$$') and token.endswith('$$'):
        inner = token[2:-2]
    elif token.startswith('$') and token.endswith('$'):
        inner = token[1:-1]
    elif token.startswith('\\(') and token.endswith('\\)'):
        inner = token[2:-2]
    elif token.startswith('\\[') and token.endswith('\\]'):
        inner = token[2:-2]
    else:
        return None

    if (
        re.search(r'[А-Яа-яЁё]', inner)
        and not re.search(r'[\\{}]', inner)
    ):
        return inner

    textbf = TEXTBF_PATTERN.fullmatch(inner)
    if textbf and re.search(r'[А-Яа-яЁё]', textbf.group(1)):
        return textbf.group(1)
    return None


def _is_turtle_algorithm(text):
    return (
        ('Повтори' in text or TURTLE_NUMBER_PATTERN.search(text))
        and 'Команда1' not in text
        and '—' not in text
        and 'означа' not in text
    )


def _normalize_turtle_algorithms(html):
    def strong_replace(match):
        inner = match.group(1)
        text = re.sub(r'<[^>]+>', '', inner).strip()
        tail = html[match.end():match.end() + 10].lstrip()
        is_command_line = (
            text in ('Поднять хвост', 'Опустить хвост')
            and not tail.startswith((',', '—', '(', 'означ'))
        )
        if _is_turtle_algorithm(text) or is_command_line:
            return inner
        return match.group(0)

    html = STRONG_PATTERN.sub(strong_replace, html)

    def pre_replace(match):
        content = match.group(1)
        if not TURTLE_COMMAND_PATTERN.search(content):
            return match.group(0)
        content = content.replace('\r\n', '\n').replace('\r', '\n')
        content = content.strip('\n')
        return '<p>' + content.replace('\n', '<br>') + '</p>'

    html = PRE_CODE_PATTERN.sub(pre_replace, html)

    def code_replace(match):
        content = match.group(1)
        if '<' in content or not TURTLE_COMMAND_PATTERN.search(content):
            return match.group(0)
        content = content.replace('\r\n', '\n').replace('\r', '\n')
        return content.replace('\n', '<br>')

    return CODE_PATTERN.sub(code_replace, html)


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
    math_tokens = [
        _normalize_cyrillic_math_token(token) or token
        for token in math_tokens
    ]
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
    html = _normalize_cyrillic_code(html)
    if (
        task is not None
        and getattr(task, 'topic', None) is not None
        and task.topic.order == 6
    ):
        html = _normalize_turtle_algorithms(html)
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
