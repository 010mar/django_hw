"""Scrape Yandex Education EGE Informatics tasks into an import JSON.

Usage:
    python scripts/scrape_yandex.py --numbers 1-5
    python scripts/scrape_yandex.py --numbers 1-5 --limit 20 --out ../yandex_export

The export is intended for a personal archive. Keep it outside the repository.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import requests

API_URL = 'https://education.yandex.ru/api/v5/gpttr'
SUBJECT_ID = 'ac7328ca-dd3d-4bea-8566-9c3177273a57'
USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0 Safari/537.36'
)
DEFAULT_BANK = 'Яндекс ЕГЭ Информатика'
DIFFICULTY_MAP = {1: 0, 2: 1, 3: 2, 4: 2}
ATTACHMENT_EXTENSIONS = {'csv', 'xls', 'xlsx', 'ods', 'txt'}
IMAGE_EXTENSIONS = {'.gif', '.jpeg', '.jpg', '.png', '.svg', '.webp'}
CONTENT_TYPE_EXTENSIONS = {
    'image/gif': '.gif',
    'image/jpeg': '.jpg',
    'image/png': '.png',
    'image/svg+xml': '.svg',
    'image/webp': '.webp',
}
MARKDOWN_IMAGE_RE = re.compile(r'!\[[^\]]*\]\((https?://[^)\s]+)\)')
HTML_IMAGE_RE = re.compile(
    r'<img\b[^>]*\bsrc=["\'](https?://[^"\']+)["\'][^>]*>',
    re.IGNORECASE,
)
MAX_IMAGE_SIZE = 10 * 1024 * 1024
MAX_ATTACHMENT_SIZE = 20 * 1024 * 1024
COMPRESS_EXTENSIONS = {'.csv', '.txt'}
COMPRESS_THRESHOLD = 1024 * 1024


def log(message: str) -> None:
    print(message, flush=True)


def parse_numbers(value: str) -> set[int]:
    numbers: set[int] = set()
    for part in value.replace(' ', '').split(','):
        if not part:
            continue
        if '-' in part:
            start, end = part.split('-', 1)
            numbers.update(range(int(start), int(end) + 1))
        else:
            numbers.add(int(part))
    return numbers


def call_api(session: requests.Session, payload: dict, retries: int = 4) -> dict:
    last_error = None
    for attempt in range(retries):
        try:
            response = session.post(
                API_URL,
                json=[payload],
                timeout=60,
            )
            if response.status_code in (429, 500, 502, 503, 504):
                last_error = f'HTTP {response.status_code}'
                time.sleep(2 * (attempt + 1))
                continue
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = str(exc)
            time.sleep(2 * (attempt + 1))
    raise SystemExit(f'API error: {last_error}')


def fetch_categories(session: requests.Session) -> list[dict]:
    result = call_api(session, {
        'type': 'get_tasks_with_categories_request_item',
        'subject_id': SUBJECT_ID,
    })
    return result.get('data') or []


def fetch_items(
    session: requests.Session,
    category_ids: list[str],
    delay: float,
) -> dict[str, dict]:
    items: dict[str, dict] = {}
    page = 1
    while True:
        result = call_api(session, {
            'type': 'get_task_list_request',
            'category_ids': category_ids,
            'params': {'page': page, 'size': 100},
            'order': [
                ['difficulty_level', 'ascending'],
                ['dt_created', 'descending'],
            ],
            'use_linked': False,
            'subject_id': SUBJECT_ID,
            'use_special': False,
        })
        page_items = result.get('items') or []
        for item in page_items:
            items[item['task_id']] = item
        pages = result.get('pages') or 1
        log(f'  страница {page}/{pages}: всего задач {len(items)}')
        if page >= pages:
            break
        page += 1
        time.sleep(delay)
    return items


def safe_excerpt(url: str, content_type: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return suffix
    mime = (content_type or '').split(';', 1)[0].strip().lower()
    return CONTENT_TYPE_EXTENSIONS.get(mime, '.png')


def safe_filename(name: str, fallback: str) -> str:
    name = Path(name or '').name
    name = re.sub(r'[^0-9A-Za-zА-Яа-яЁё._ -]+', '_', name).strip(' .')
    return name or fallback


def download(
    session: requests.Session,
    url: str,
    target: Path,
    max_size: int,
) -> str:
    if target.exists():
        return ''
    target.parent.mkdir(parents=True, exist_ok=True)
    with session.get(url, stream=True, timeout=90) as response:
        response.raise_for_status()
        content_type = response.headers.get('content-type', '')
        total = 0
        with target.open('wb') as handle:
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if max_size and total > max_size:
                    raise ValueError('file too large')
                handle.write(chunk)
    return content_type


def download_image(
    session: requests.Session,
    url: str,
    images_dir: Path,
    cache: dict[str, dict],
    counters: dict[str, int],
) -> dict | None:
    if url in cache:
        return cache[url]
    key = str(uuid.uuid4())
    temp_target = images_dir / f'{key}.tmp'
    try:
        content_type = download(
            session, url, temp_target, MAX_IMAGE_SIZE,
        )
    except (requests.RequestException, ValueError, OSError) as exc:
        counters['missing_images'] += 1
        temp_target.unlink(missing_ok=True)
        log(f'    изображение пропущено: {exc}')
        return None
    suffix = safe_excerpt(url, content_type)
    target = images_dir / f'{key}{suffix}'
    temp_target.replace(target)
    info = {'key': key, 'file': f'images/{target.name}'}
    cache[url] = info
    counters['images'] += 1
    time.sleep(0.05)
    return info


def extract_answers(markup: dict) -> list[str]:
    answers: list[str] = []
    for control in markup.get('answer_control_layout') or []:
        content = control.get('content') or {}
        raw = content.get('correct_answers')
        if raw is None or raw == '':
            continue
        if isinstance(raw, list):
            for row in raw:
                if isinstance(row, list):
                    answers.extend(str(cell) for cell in row if str(cell) != '')
                elif row != '':
                    answers.append(str(row))
        else:
            answers.append(str(raw))
    return answers


def build_body(
    session: requests.Session,
    item: dict,
    images_dir: Path,
    image_cache: dict[str, dict],
    counters: dict[str, int],
) -> tuple[str, list[dict]]:
    markup = item.get('markup') or {}
    parts = []
    for block in markup.get('layout') or []:
        kind = block.get('kind')
        content = block.get('content') or {}
        if kind == 'text':
            parts.append(content.get('text') or '')
        elif kind == 'image':
            url = content.get('url') or content.get('src')
            if url:
                parts.append(f'![image]({url})')
        else:
            parts.append(content.get('text') or '')
    body = '\n\n'.join(part for part in parts if part).strip()
    task_images: dict[str, str] = {}

    def replace_image(url: str) -> str:
        info = download_image(session, url, images_dir, image_cache, counters)
        if info is None:
            return ''
        task_images[info['key']] = info['file']
        return f'[[img:{info["key"]}]]'

    body = MARKDOWN_IMAGE_RE.sub(
        lambda match: replace_image(match.group(1)), body,
    )
    body = HTML_IMAGE_RE.sub(
        lambda match: replace_image(match.group(1)), body,
    )
    images = [
        {'key': key, 'file': file}
        for key, file in task_images.items()
    ]
    return body, images


def save_attachment(
    session: requests.Session,
    url: str,
    target: Path,
    title: str,
    counters: dict[str, int],
) -> tuple[str, str] | None:
    extension = Path(title).suffix.lower()
    with session.get(url, stream=True, timeout=90) as response:
        response.raise_for_status()
        if extension in COMPRESS_EXTENSIONS:
            data = response.content
            if len(data) > MAX_ATTACHMENT_SIZE:
                raise ValueError('file too large')
            if len(data) > COMPRESS_THRESHOLD:
                zip_target = target.with_name(target.name + '.zip')
                with zipfile.ZipFile(
                    zip_target, 'w', zipfile.ZIP_DEFLATED, compresslevel=9,
                ) as archive:
                    archive.writestr(title, data)
                counters['compressed'] += 1
                return zip_target.name, f'{title}.zip'
            target.write_bytes(data)
            return target.name, title

        total = 0
        with target.open('wb') as handle:
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_ATTACHMENT_SIZE:
                    raise ValueError('file too large')
                handle.write(chunk)
    return target.name, title


def build_attachments(
    session: requests.Session,
    item: dict,
    files_dir: Path,
    counters: dict[str, int],
) -> list[dict]:
    attachments = []
    for resource in (item.get('markup') or {}).get('resources') or []:
        url = resource.get('link')
        title = resource.get('title') or 'file'
        extension = Path(title).suffix.lower().lstrip('.')
        if not url or extension not in ATTACHMENT_EXTENSIONS:
            counters['skipped_resources'] += 1
            continue
        name = safe_filename(title, f'{item["task_id"][:8]}.{extension}')
        target = files_dir / f'{item["task_id"][:8]}_{name}'
        try:
            saved = save_attachment(session, url, target, title, counters)
        except (requests.RequestException, ValueError, OSError) as exc:
            counters['missing_files'] += 1
            log(f'    файл пропущен: {exc}')
            continue
        if saved is None:
            continue
        file_name, original_name = saved
        attachments.append({
            'file': f'files/{file_name}',
            'original_name': original_name,
        })
        counters['files'] += 1
        time.sleep(0.05)
    return attachments


def build_task(
    session: requests.Session,
    item: dict,
    out_dir: Path,
    image_cache: dict[str, dict],
    counters: dict[str, int],
) -> dict:
    markup = item.get('markup') or {}
    number = int(item.get('number') or 0)
    answers = extract_answers(markup)
    body, images = build_body(
        session, item, out_dir / 'images', image_cache, counters,
    )
    attachments = build_attachments(
        session, item, out_dir / 'files', counters,
    )

    task_type = 'text'
    correct_answer = ''
    gaps: list[str] = []
    if len(answers) == 1:
        answer = answers[0].strip()
        if '\n' in answer or '|' in answer:
            task_type = 'gap'
            gaps = [answer.replace('|', '\n')]
        else:
            correct_answer = answer
    elif len(answers) > 1:
        task_type = 'gap'
        gaps = answers

    if not answers:
        counters['missing_answers'] += 1

    return {
        'external_id': item['task_id'],
        'number': number,
        'topic': item.get('topic_name') or f'Задание {number}',
        'difficulty': DIFFICULTY_MAP.get(
            item.get('difficulty_level'), 0,
        ),
        'type': task_type,
        'comment': 'Яндекс Учебник',
        'body': body,
        'correct_answer': correct_answer,
        'gaps': gaps,
        'images': images,
        'attachments': attachments,
        'missing_answer': not answers,
        'series_id': item.get('task_series_id'),
        'source_url': (
            f'https://education.yandex.ru/ege/inf/task/{item["task_id"]}'
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description='Скачать задания Яндекс Учебника в JSON для import_tasks.',
    )
    parser.add_argument('--numbers', default='1-5')
    parser.add_argument('--bank', default=DEFAULT_BANK)
    parser.add_argument('--out', default='')
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--delay', type=float, default=0.3)
    parser.add_argument('--refresh', action='store_true')
    args = parser.parse_args()

    numbers = parse_numbers(args.numbers)
    label = args.numbers.replace(',', '_')
    out_dir = Path(args.out).expanduser() if args.out else (
        Path.home() / f'yandex_export_inf_{label}'
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'raw').mkdir(exist_ok=True)
    (out_dir / 'images').mkdir(exist_ok=True)
    (out_dir / 'files').mkdir(exist_ok=True)

    session = requests.Session()
    session.headers.update({
        'User-Agent': USER_AGENT,
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'Referer': 'https://education.yandex.ru/ege/inf/tasks',
    })

    log(f'Задания: {sorted(numbers)}; папка: {out_dir}')
    categories = fetch_categories(session)
    category_ids: list[str] = []
    topic_names: dict[int, str] = {}
    for row in categories:
        number = row.get('exam_task_number')
        if number not in numbers:
            continue
        skill = row.get('exam_task_tested_skill') or ''
        topic_names[number] = (
            f'Задание {number}. {skill}' if skill else f'Задание {number}'
        )
        category_ids.extend(
            category['exam_task_category_id']
            for category in row.get('task_categories') or []
        )

    raw_path = out_dir / 'raw' / f'items_{label}.json'
    if raw_path.exists() and not args.refresh:
        log(f'Использую сохранённые данные: {raw_path}')
        items = json.loads(raw_path.read_text(encoding='utf-8'))
    else:
        items = fetch_items(session, category_ids, args.delay)
        raw_path.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    selected = [
        item for item in items.values()
        if int(item.get('number') or 0) in numbers
    ]
    selected.sort(key=lambda item: (
        int(item.get('number') or 0), item['task_id'],
    ))
    if args.limit:
        selected = selected[:args.limit]

    counters = {
        'tasks': 0, 'images': 0, 'files': 0, 'compressed': 0,
        'missing_images': 0, 'missing_files': 0,
        'missing_answers': 0, 'skipped_resources': 0,
    }
    image_cache: dict[str, dict] = {}
    tasks = []
    for index, item in enumerate(selected, start=1):
        number = int(item.get('number') or 0)
        item['topic_name'] = topic_names.get(number, f'Задание {number}')
        tasks.append(
            build_task(session, item, out_dir, image_cache, counters),
        )
        counters['tasks'] = index
        if index % 25 == 0 or index == len(selected):
            log(f'  обработано {index}/{len(selected)}')

    topics = []
    for number in sorted({
        int(item.get('number') or 0) for item in selected
    }):
        if not number:
            continue
        topics.append({
            'name': topic_names.get(number, f'Задание {number}'),
            'order': number,
        })

    export = {
        'bank': {
            'name': args.bank,
            'description': (
                f'Личный архив Яндекс Учебника, задания {label}. '
                'Источник: education.yandex.ru'
            ),
        },
        'topics': topics,
        'tasks': tasks,
    }
    export_path = out_dir / 'export.json'
    export_path.write_text(
        json.dumps(export, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )

    log('')
    log(f'Готово: {counters["tasks"]} задач')
    log(
        f'Изображений: {counters["images"]}, файлов: {counters["files"]}, '
        f'сжато в zip: {counters["compressed"]}, '
        f'без ответа: {counters["missing_answers"]}, '
        f'ошибок изображений: {counters["missing_images"]}, '
        f'ошибок файлов: {counters["missing_files"]}.',
    )
    log(f'Экспорт: {export_path}')
    log(
        'Импорт: python manage.py import_tasks '
        f'--file "{export_path}" --media-dir "{out_dir}" '
        f'--bank "{args.bank}"',
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
