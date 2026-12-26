import io
import os
import zipfile
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, IntegerField, Max, Prefetch, Q, Value
from django.db.models.functions import Cast, StrIndex, Substr
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from PIL import Image

from accounts.decorators import teacher_required
from sandbox.runner import get_runner

from .forms import (
    AnswerOptionFormSet,
    CourseForm,
    CourseModuleForm,
    LessonForm,
    TaskBankForm,
    TaskBlockFormSet,
    TaskForm,
    TestCaseFormSet,
    TopicForm,
    task_number_sort_key,
)
from .models import (
    ALLOWED_ATTACHMENT_EXTENSIONS,
    IMAGE_TOKEN_PATTERN,
    AnswerOption,
    Course,
    CourseModule,
    Lesson,
    LessonTask,
    Task,
    TaskAttachment,
    TaskBank,
    TaskBlock,
    TaskImage,
    TestCase,
    Topic,
)

MAX_INLINE_IMAGE_SIZE = 10 * 1024 * 1024
MAX_ATTACHMENT_SIZE = 20 * 1024 * 1024
PAGE_SIZE = 100


def _querystring_without_page(request) -> str:
    params = request.GET.copy()
    params.pop('page', None)
    return params.urlencode()


def _order_tasks_by_sequence(queryset):
    return queryset.annotate(
        task_seq=Cast(
            Substr('task_number', StrIndex('task_number', Value('_')) + 1),
            IntegerField(),
        ),
    ).order_by('topic__order', 'task_seq', 'pk')


@teacher_required
def task_list(request):
    tasks = (
        Task.objects
        .filter(author=request.user)
        .select_related('author', 'bank', 'topic')
        .prefetch_related('related_tasks')
        .order_by('bank_id', 'topic__order', 'pk')
    )
    bank_id = request.GET.get('bank')
    if bank_id:
        tasks = tasks.filter(bank_id=bank_id)
    banks = TaskBank.objects.filter(author=request.user)
    page_obj = Paginator(tasks, PAGE_SIZE).get_page(request.GET.get('page'))
    return render(request, 'tasks/task_list.html', {
        'tasks': page_obj.object_list,
        'page_obj': page_obj,
        'querystring': _querystring_without_page(request),
        'banks': banks,
        'current_bank': bank_id,
    })


@teacher_required
def bank_list(request):
    banks = TaskBank.objects.filter(author=request.user)
    return render(request, 'tasks/bank_list.html', {'banks': banks})


@teacher_required
def bank_create(request):
    form = TaskBankForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        bank = form.save(commit=False)
        bank.author = request.user
        bank.save()
        messages.success(request, 'База задач создана.')
        return redirect('bank_detail', pk=bank.pk)
    return render(request, 'tasks/bank_form.html', {'form': form, 'is_create': True})


@teacher_required
def bank_detail(request, pk):
    bank = get_object_or_404(TaskBank, pk=pk, author=request.user)

    task_number = request.GET.get('task_number', '').strip()
    if task_number:
        try:
            task = Task.objects.get(pk=int(task_number), bank=bank, author=request.user)
            return redirect(task.get_absolute_url())
        except (ValueError, Task.DoesNotExist):
            pass

    tasks = (
        bank.tasks
        .select_related('author', 'topic')
        .prefetch_related(
            'answer_options', 'attachments', 'blocks', 'inline_images',
            'related_tasks', 'test_cases',
        )
    )
    topics = (
        bank.topics
        .annotate(task_count=Count('tasks'))
        .order_by('order', 'name')
    )

    topic_names = [topic.name for topic in topics]
    is_variant_bank = bool(topic_names) and all(
        name.startswith('Вариант ') for name in topic_names
    )

    current_topic = None
    current_task = None
    current_variant = None

    if is_variant_bank:
        task_param = request.GET.get('task')
        if task_param is not None:
            current_task = _parse_id(task_param)
            if current_task is not None and not 1 <= current_task <= 27:
                current_task = None

        variant_param = request.GET.get('variant')
        if variant_param is not None:
            current_variant = _parse_id(variant_param)
            if current_variant is not None and not topics.filter(
                order=current_variant,
            ).exists():
                current_variant = None
        elif current_task is None:
            current_variant = (
                topics.filter(order=1).values_list('order', flat=True).first()
            )

        if current_variant is not None:
            current_topic = topics.filter(order=current_variant).first()
            tasks = tasks.filter(topic__order=current_variant)
        if current_task is not None:
            tasks = tasks.filter(task_number__endswith=f'_{current_task}')
    else:
        topic_param = request.GET.get('topic_id')
        if topic_param is None:
            current_topic = topics.filter(order=1).first()
            if current_topic is not None:
                tasks = tasks.filter(topic=current_topic)
        else:
            topic_id = _parse_id(topic_param)
            if topic_id:
                current_topic = topics.filter(pk=topic_id).first()
                if current_topic:
                    tasks = tasks.filter(topic=current_topic)

    task_type = request.GET.get('type', '').strip()
    if task_type in Task.Type.values:
        tasks = tasks.filter(type=task_type)
    source = request.GET.get('source', '').strip()
    if source in Task.Source.values:
        tasks = tasks.filter(source=source)
    difficulty = request.GET.get('difficulty', '').strip()
    if difficulty in Task.Difficulty.values:
        tasks = tasks.filter(difficulty=difficulty)
    number_query = request.GET.get('number', '').strip()
    if number_query:
        tasks = tasks.filter(task_number__icontains=number_query)
    order = request.GET.get('order', 'new')
    if is_variant_bank:
        tasks = _order_tasks_by_sequence(tasks)
        current_order = 'sequence'
    elif order == 'old':
        tasks = tasks.order_by('created_at', 'pk')
        current_order = order
    else:
        tasks = tasks.order_by('-created_at', '-pk')
        current_order = order
    show_related = request.GET.get('related') == '1'

    page_size = 30 if is_variant_bank else 20
    page_obj = Paginator(tasks, page_size).get_page(request.GET.get('page'))
    return render(request, 'tasks/bank_detail.html', {
        'bank': bank,
        'all_banks': TaskBank.objects.filter(
            author=request.user,
        ).order_by('name'),
        'topics': topics,
        'tasks': page_obj.object_list,
        'page_obj': page_obj,
        'querystring': _querystring_without_page(request),
        'current_topic': current_topic,
        'topic_form': TopicForm(),
        'current_type': task_type,
        'current_source': source,
        'current_difficulty': difficulty,
        'current_order': current_order,
        'number_query': number_query,
        'show_related': show_related,
        'type_choices': Task.Type.choices,
        'source_choices': Task.Source.choices,
        'difficulty_choices': Task.Difficulty.choices,
        'is_variant_bank': is_variant_bank,
        'task_number_options': range(1, 28),
        'variant_options': [topic.order for topic in topics if topic.order],
        'current_task': current_task,
        'current_variant': current_variant,
    })


@teacher_required
def topic_create(request, pk):
    bank = get_object_or_404(TaskBank, pk=pk, author=request.user)
    if request.method == 'POST':
        form = TopicForm(request.POST)
        if form.is_valid():
            name = form.cleaned_data['name']
            if any(t.name.strip().lower() == name.lower() for t in bank.topics.all()):
                messages.error(request, 'Тема с таким названием уже есть в этой базе.')
            else:
                topic = form.save(commit=False)
                topic.bank = bank
                last_order = bank.topics.aggregate(Max('order'))['order__max'] or 0
                topic.order = last_order + 1
                topic.save()
                messages.success(request, 'Тема добавлена.')
    return redirect('bank_detail', pk=bank.pk)


@teacher_required
def topic_delete(request, pk):
    topic = get_object_or_404(Topic, pk=pk, bank__author=request.user)
    bank_id = topic.bank_id
    if request.method == 'POST':
        topic.delete()
        messages.success(request, 'Тема удалена.')
    return redirect('bank_detail', pk=bank_id)


@teacher_required
def bank_edit(request, pk):
    bank = get_object_or_404(TaskBank, pk=pk, author=request.user)
    form = TaskBankForm(request.POST or None, instance=bank)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'База задач обновлена.')
        return redirect('bank_detail', pk=bank.pk)
    return render(request, 'tasks/bank_form.html', {
        'form': form,
        'is_create': False,
        'bank': bank,
    })


@teacher_required
def bank_delete(request, pk):
    bank = get_object_or_404(TaskBank, pk=pk, author=request.user)
    if request.method == 'POST':
        bank.delete()
        _reset_sequence_if_empty(Task)
        _reset_sequence_if_empty(Topic)
        _reset_sequence_if_empty(TaskBank)
        messages.success(request, 'База задач удалена.')
    return redirect('bank_list')


def _save_formsets(task, option_formset, case_formset):
    for obj in option_formset.save(commit=False):
        if obj.text.strip():
            obj.task = task
            obj.save()
    for obj in option_formset.deleted_objects:
        obj.delete()
    for obj in case_formset.save(commit=False):
        if obj.expected_output.strip():
            obj.task = task
            obj.save()
    for obj in case_formset.deleted_objects:
        obj.delete()


def _save_blocks(task, block_formset):
    blocks = []
    for index, form in enumerate(block_formset.forms):
        cleaned = getattr(form, 'cleaned_data', None)
        if not cleaned or cleaned.get('DELETE'):
            continue
        kind = cleaned.get('kind') or TaskBlock.Kind.TEXT
        if kind == TaskBlock.Kind.GAP:
            value = (cleaned.get('answers') or '').strip()
        else:
            value = (cleaned.get('text') or '').strip()
        if not value:
            continue
        try:
            position = int(cleaned.get('order'))
        except (TypeError, ValueError):
            position = index
        blocks.append((position, index, kind, value))
    blocks.sort(key=lambda item: (item[0], item[1]))

    rows = []
    for order, (_, _, kind, value) in enumerate(blocks):
        if kind == TaskBlock.Kind.GAP:
            rows.append(TaskBlock(
                task=task, kind=TaskBlock.Kind.GAP, answers=value, order=order,
            ))
        else:
            rows.append(TaskBlock(
                task=task, kind=TaskBlock.Kind.TEXT, text=value, order=order,
            ))
    task.blocks.all().delete()
    TaskBlock.objects.bulk_create(rows)


def _apply_gap_auto_flags(task):
    if task.type != Task.Type.GAP:
        return
    gap_count = task.blocks.filter(kind=TaskBlock.Kind.GAP).count()
    if gap_count <= 1:
        return
    update_fields = []
    if not task.show_cell_results:
        task.show_cell_results = True
        update_fields.append('show_cell_results')
    if task.points == gap_count and not task.score_by_cells:
        task.score_by_cells = True
        update_fields.append('score_by_cells')
    if update_fields:
        task.save(update_fields=update_fields)


def _attachment_errors(files):
    errors = []
    for upload in files:
        ext = os.path.splitext(upload.name)[1].lower().lstrip('.')
        if ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
            errors.append(
                f'Файл «{upload.name}»: недопустимый формат. '
                'Разрешены xls, ods и txt.'
            )
        elif upload.size > MAX_ATTACHMENT_SIZE:
            errors.append(f'Файл «{upload.name}» больше 20 МБ.')
    return errors


def _save_attachments(task, files):
    for upload in files:
        TaskAttachment.objects.create(
            task=task,
            file=upload,
            original_name=os.path.basename(upload.name)[:255],
        )


def _reset_sequence_if_empty(model):
    if model.objects.exists():
        return
    if connection.vendor != 'sqlite':
        return
    with connection.cursor() as cursor:
        cursor.execute(
            'DELETE FROM sqlite_sequence WHERE name = %s',
            [model._meta.db_table],
        )


def _inline_images_for_request(request, task=None):
    if request.method == 'POST':
        tokens = set(IMAGE_TOKEN_PATTERN.findall(request.POST.get('body', '')))
        return TaskImage.objects.filter(author=request.user, token__in=tokens)
    if task is not None:
        return task.inline_images.all()
    return TaskImage.objects.none()


def _sync_task_images(task):
    tokens = set(IMAGE_TOKEN_PATTERN.findall(task.body or ''))
    for image in task.inline_images.all():
        if str(image.token) not in tokens:
            image.delete()
    if tokens:
        TaskImage.objects.filter(
            token__in=tokens,
            author=task.author,
            task__isnull=True,
        ).update(task=task)


def _validate_formsets(task, option_formset, case_formset, block_formset):
    errors = []
    real_options = [
        d for d in option_formset.cleaned_data
        if d and not d.get('DELETE') and (d.get('text') or '').strip()
    ]
    real_cases = [
        d for d in case_formset.cleaned_data
        if d and not d.get('DELETE') and (d.get('expected_output') or '').strip()
    ]
    real_gap_blocks = [
        d for d in block_formset.cleaned_data
        if d and not d.get('DELETE')
        and (d.get('kind') or TaskBlock.Kind.TEXT) == TaskBlock.Kind.GAP
        and (d.get('answers') or '').strip()
    ]
    if task.type == Task.Type.PROGRAMMING and not real_cases:
        errors.append('Добавьте хотя бы один тест для задачи на программирование.')
    if task.type == Task.Type.TEXT and task.answer_mode == Task.AnswerMode.CHOICE:
        if not real_options:
            errors.append('Добавьте хотя бы один вариант ответа.')
        elif not any(d.get('is_correct') for d in real_options):
            errors.append('Отметьте хотя бы один правильный вариант.')
    if task.type == Task.Type.GAP and not real_gap_blocks:
        errors.append('Добавьте хотя бы один пропуск с правильным ответом.')
    return errors


@teacher_required
def task_create(request):
    lesson_id = _parse_id(request.GET.get('lesson') or request.POST.get('lesson_id'))
    lesson = None
    if lesson_id:
        lesson = get_object_or_404(Lesson, pk=lesson_id, author=request.user)
    initial_bank = _parse_id(request.GET.get('bank'))
    if initial_bank and not TaskBank.objects.filter(
            pk=initial_bank, author=request.user).exists():
        initial_bank = None
    initial_topic = _parse_id(request.GET.get('topic'))
    if initial_topic and not Topic.objects.filter(
            pk=initial_topic, bank__author=request.user).exists():
        initial_topic = None
    if initial_bank and initial_topic and not Topic.objects.filter(
            pk=initial_topic, bank_id=initial_bank).exists():
        initial_topic = None
    initial = {}
    if initial_bank:
        initial['bank'] = initial_bank
    if initial_topic:
        initial['topic'] = initial_topic
    form = TaskForm(
        request.POST or None,
        request.FILES or None,
        user=request.user,
        initial=initial or None,
    )
    option_formset = AnswerOptionFormSet(
        request.POST or None,
        prefix='options',
        queryset=AnswerOption.objects.none(),
    )
    case_formset = TestCaseFormSet(
        request.POST or None,
        prefix='cases',
        queryset=TestCase.objects.none(),
    )
    block_formset = TaskBlockFormSet(
        request.POST or None,
        prefix='blocks',
        queryset=TaskBlock.objects.none(),
    )
    attachments = (
        request.FILES.getlist('attachments') if request.method == 'POST' else []
    )
    attachment_errors = _attachment_errors(attachments)
    if request.method == 'POST':
        for error in attachment_errors:
            messages.error(request, error)
        if (
            form.is_valid()
            and option_formset.is_valid()
            and case_formset.is_valid()
            and block_formset.is_valid()
        ):
            task = form.save(commit=False)
            task.author = request.user
            topic = form.cleaned_data.get('topic')
            if topic:
                last_num = (
                    Task.objects
                    .filter(topic=topic)
                    .exclude(task_number='')
                    .values_list('task_number', flat=True)
                )
                max_seq = 0
                prefix = f'{topic.order}_'
                for num in last_num:
                    if num.startswith(prefix):
                        try:
                            seq = int(num[len(prefix):])
                            if seq >= 1:
                                max_seq = max(max_seq, seq)
                        except ValueError:
                            pass
                task.task_number = f'{prefix}{max_seq + 1}'
            else:
                task.task_number = ''
            task.title = task.task_number or 'Без номера'
            formset_errors = _validate_formsets(
                task, option_formset, case_formset, block_formset,
            )
            if not formset_errors and not attachment_errors:
                task.save()
                form.save_m2m()
                _sync_task_images(task)
                _save_formsets(task, option_formset, case_formset)
                if task.type == Task.Type.GAP:
                    _save_blocks(task, block_formset)
                else:
                    task.blocks.all().delete()
                _apply_gap_auto_flags(task)
                _save_attachments(task, attachments)
                if lesson is not None:
                    next_order = (
                        lesson.entries.aggregate(Max('order'))['order__max'] or 0
                    ) + 1
                    LessonTask.objects.get_or_create(
                        lesson=lesson,
                        task=task,
                        defaults={'order': next_order},
                    )
                    messages.success(request, 'Задача создана и добавлена в пробник.')
                    url = reverse('lesson_detail', args=[lesson.pk])
                    params = {}
                    if task.bank_id:
                        params['bank'] = task.bank_id
                    if task.topic_id:
                        params['topic'] = task.topic_id
                    if params:
                        url += '?' + urlencode(params)
                    return redirect(url)
                messages.success(request, 'Задача создана.')
                return redirect(task.get_absolute_url())
            for error in formset_errors:
                messages.error(request, error)
    cancel_url = (
        reverse('lesson_detail', args=[lesson.pk])
        if lesson is not None
        else reverse('task_list')
    )
    return render(request, 'tasks/task_form.html', {
        'form': form,
        'option_formset': option_formset,
        'case_formset': case_formset,
        'block_formset': block_formset,
        'all_topics': Topic.objects.filter(bank__author=request.user).select_related('bank'),
        'inline_images': _inline_images_for_request(request),
        'is_create': True,
        'lesson': lesson,
        'cancel_url': cancel_url,
    })


@teacher_required
def task_number_preview(request):
    topic_id = request.GET.get('topic_id')
    if not topic_id:
        return JsonResponse({'task_number': ''})
    try:
        topic = Topic.objects.get(pk=topic_id, bank__author=request.user)
    except Topic.DoesNotExist:
        return JsonResponse({'task_number': ''})
    last_num = (
        Task.objects
        .filter(topic=topic)
        .exclude(task_number='')
        .values_list('task_number', flat=True)
    )
    max_seq = 0
    prefix = f'{topic.order}_'
    for num in last_num:
        if num.startswith(prefix):
            try:
                seq = int(num[len(prefix):])
                if seq >= 1:
                    max_seq = max(max_seq, seq)
            except ValueError:
                pass
    return JsonResponse({'task_number': f'{prefix}{max_seq + 1}'})


@teacher_required
def task_image_upload(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Метод не поддерживается.'}, status=405)
    upload = request.FILES.get('image')
    if upload is None:
        return JsonResponse({'error': 'Файл не передан.'}, status=400)
    if upload.size > MAX_INLINE_IMAGE_SIZE:
        return JsonResponse(
            {'error': 'Изображение не должно превышать 10 МБ.'},
            status=400,
        )
    try:
        image = Image.open(upload)
        image.verify()
    except Exception:
        return JsonResponse(
            {'error': 'Не удалось распознать изображение.'},
            status=400,
        )
    upload.seek(0)
    task_image = TaskImage.objects.create(author=request.user, image=upload)
    return JsonResponse({
        'token': str(task_image.token),
        'url': task_image.image_url,
    })


def _get_task(request, pk, bank_pk=None):
    filters = {'pk': pk, 'author': request.user}
    if bank_pk is not None:
        filters['bank_id'] = bank_pk
    return get_object_or_404(Task, **filters)


@teacher_required
def task_detail(request, pk, bank_pk=None):
    task = _get_task(request, pk, bank_pk)
    canonical_url = task.get_absolute_url()
    if request.path != canonical_url:
        return redirect(canonical_url)
    return render(request, 'tasks/task_detail.html', {'task': task})


def _trainer_result(request, task):
    details = []
    if task.type == Task.Type.TEXT:
        if task.answer_mode == Task.AnswerMode.CHOICE:
            option_id = _parse_id(request.POST.get('answer_option'))
            option = task.answer_options.filter(pk=option_id).first()
            if option is None:
                return {
                    'correct': False,
                    'details': ['Выберите вариант ответа.'],
                }
            details.append(f'Ваш ответ: {option.text}')
            return {'correct': option.is_correct, 'details': details}
        given = (request.POST.get('answer_text') or '').strip()
        details.append(f'Ваш ответ: {given or "—"}')
        if not task.is_short_answer_correct(given):
            details.append(f'Правильный ответ: {task.correct_answer}')
        return {'correct': task.is_short_answer_correct(given), 'details': details}

    if task.type == Task.Type.GAP:
        blocks = list(task.blocks.all())
        correct_count = 0
        gap_count = 0
        for index, block in enumerate(blocks, start=1):
            if block.kind != TaskBlock.Kind.GAP:
                continue
            gap_count += 1
            value = request.POST.get(f'gap_{index}', '')
            is_correct = block.is_correct(
                value, case_sensitive=task.case_sensitive,
            )
            if is_correct:
                correct_count += 1
            if task.show_cell_results or not is_correct:
                details.append(
                    f'Пропуск {gap_count}: '
                    f'{"верно" if is_correct else "неверно"}',
                )
        all_correct = bool(gap_count) and correct_count == gap_count
        return {
            'correct': all_correct,
            'partial': bool(correct_count) and not all_correct,
            'details': details,
        }

    code = request.POST.get('code', '')
    tests = list(task.test_cases.all().order_by('order', 'id'))
    if not tests:
        return {
            'correct': False,
            'details': ['У задачи не настроены тесты.'],
        }
    runner = get_runner()
    all_correct = True
    for test in tests:
        result = runner.check(
            code,
            input_data=test.input_data,
            expected_output=test.expected_output,
            time_limit_ms=task.time_limit_ms,
            memory_limit_mb=task.memory_limit_mb,
        )
        label = 'Открытый' if test.is_public else 'Скрытый'
        if result.verdict == 'ok':
            details.append(f'Тест {label}: OK')
            continue
        all_correct = False
        if result.verdict == 'tle':
            details.append(f'Тест {label}: превышено время')
        elif result.verdict == 're':
            details.append(f'Тест {label}: ошибка выполнения')
        elif result.verdict == 'ce':
            details.append(f'Ошибка компиляции: {result.details}')
        else:
            details.append(f'Тест {label}: неправильный ответ')
        break
    return {'correct': all_correct, 'details': details}


@teacher_required
def task_train(request, pk, bank_pk=None):
    task = _get_task(request, pk, bank_pk)
    result = None
    if request.method == 'POST':
        result = _trainer_result(request, task)
    return render(request, 'tasks/task_train.html', {
        'task': task,
        'result': result,
    })


@teacher_required
def task_edit(request, pk, bank_pk=None):
    task = _get_task(request, pk, bank_pk)
    form = TaskForm(request.POST or None, request.FILES or None, instance=task, user=request.user)
    option_formset = AnswerOptionFormSet(
        request.POST or None,
        prefix='options',
        queryset=AnswerOption.objects.filter(task=task),
    )
    case_formset = TestCaseFormSet(
        request.POST or None,
        prefix='cases',
        queryset=TestCase.objects.filter(task=task),
    )
    block_formset = TaskBlockFormSet(
        request.POST or None,
        prefix='blocks',
        queryset=TaskBlock.objects.filter(task=task),
    )
    attachments = (
        request.FILES.getlist('attachments') if request.method == 'POST' else []
    )
    attachment_errors = _attachment_errors(attachments)
    if request.method == 'POST':
        for error in attachment_errors:
            messages.error(request, error)
        if (
            form.is_valid()
            and option_formset.is_valid()
            and case_formset.is_valid()
            and block_formset.is_valid()
        ):
            saved_task = form.save(commit=False)
            formset_errors = _validate_formsets(
                saved_task, option_formset, case_formset, block_formset,
            )
            if not formset_errors and not attachment_errors:
                saved_task.save()
                form.save_m2m()
                _sync_task_images(saved_task)
                _save_formsets(saved_task, option_formset, case_formset)
                if saved_task.type == Task.Type.GAP:
                    _save_blocks(saved_task, block_formset)
                else:
                    saved_task.blocks.all().delete()
                _apply_gap_auto_flags(saved_task)
                remove_ids = request.POST.getlist('remove_attachments')
                if remove_ids:
                    saved_task.attachments.filter(pk__in=remove_ids).delete()
                _save_attachments(saved_task, attachments)
                messages.success(request, 'Задача обновлена.')
                return redirect(saved_task.get_absolute_url())
            for error in formset_errors:
                messages.error(request, error)
    return render(request, 'tasks/task_form.html', {
        'form': form,
        'option_formset': option_formset,
        'case_formset': case_formset,
        'block_formset': block_formset,
        'all_topics': Topic.objects.filter(bank__author=request.user).select_related('bank'),
        'inline_images': _inline_images_for_request(request, task),
        'attachments': task.attachments.all(),
        'is_create': False,
        'task': task,
    })


@teacher_required
def task_delete(request, pk, bank_pk=None):
    task = _get_task(request, pk, bank_pk)
    if request.method == 'POST':
        task.delete()
        _reset_sequence_if_empty(Task)
        messages.success(request, 'Задача удалена.')
    return redirect('task_list')


@teacher_required
def lesson_list(request):
    lessons = Lesson.objects.filter(author=request.user).prefetch_related('entries')
    return render(request, 'tasks/lesson_list.html', {'lessons': lessons})


@teacher_required
def lesson_create(request):
    form = LessonForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        lesson = form.save(commit=False)
        lesson.author = request.user
        lesson.save()
        messages.success(request, 'Урок создан.')
        return redirect('lesson_detail', pk=lesson.pk)
    return render(request, 'tasks/lesson_form.html', {'form': form, 'is_create': True})


def _parse_id(value):
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


@teacher_required
def lesson_detail(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk, author=request.user)
    base_tasks = Task.objects.filter(author=request.user)
    banks = (
        TaskBank.objects
        .filter(author=request.user, tasks__in=base_tasks)
        .distinct()
        .order_by('name')
    )
    all_topics = (
        Topic.objects
        .filter(bank__author=request.user, tasks__in=base_tasks)
        .select_related('bank')
        .distinct()
        .order_by('order', 'name')
    )
    bank_id = _parse_id(request.GET.get('bank'))
    topics = all_topics
    if bank_id:
        topics = topics.filter(bank_id=bank_id)
    topic_id = _parse_id(request.GET.get('topic'))
    current_topic = None
    tasks = []
    if topic_id:
        current_topic = topics.filter(pk=topic_id).first()
        if current_topic:
            tasks = list(
                base_tasks
                .filter(topic_id=topic_id)
                .select_related('bank', 'topic')
                .prefetch_related('answer_options', 'related_tasks')
            )
            tasks.sort(
                key=lambda task: (
                    task_number_sort_key(task.task_number or ''),
                    task.pk,
                ),
            )
    lesson_task_ids = set(
        lesson.entries.values_list('task_id', flat=True)
    )
    create_params = {'lesson': lesson.pk}
    if bank_id:
        create_params['bank'] = bank_id
    if topic_id:
        create_params['topic'] = topic_id
    create_task_url = reverse('task_create') + '?' + urlencode(create_params)
    return render(request, 'tasks/lesson_detail.html', {
        'lesson': lesson,
        'banks': banks,
        'all_topics': all_topics,
        'topics': topics,
        'tasks': tasks,
        'current_bank_id': bank_id,
        'current_topic': current_topic,
        'lesson_task_ids': lesson_task_ids,
        'create_task_url': create_task_url,
    })


def _lesson_redirect(pk, data):
    url = reverse('lesson_detail', args=[pk])
    params = {}
    bank_id = data.get('bank')
    topic_id = data.get('topic')
    if bank_id:
        params['bank'] = bank_id
    if topic_id:
        params['topic'] = topic_id
    if params:
        url += '?' + urlencode(params)
    return url


def _is_ajax(request):
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _lesson_entries_payload(lesson):
    entries = list(
        lesson.entries.select_related('task').order_by('order', 'id')
    )
    return JsonResponse({
        'ok': True,
        'count': len(entries),
        'lesson_task_ids': [entry.task_id for entry in entries],
        'entries': [
            {
                'task_id': entry.task_id,
                'order': entry.order,
                'title': entry.task.title,
                'type': entry.task.get_type_display(),
            }
            for entry in entries
        ],
    })


@teacher_required
def lesson_quick_add_task(request, pk, task_id):
    lesson = get_object_or_404(Lesson, pk=pk, author=request.user)
    if request.method != 'POST':
        return redirect('lesson_detail', pk=pk)
    task = get_object_or_404(Task, pk=task_id, author=request.user)
    ajax = _is_ajax(request)
    if lesson.entries.filter(task=task).exists():
        if not ajax:
            messages.info(request, 'Задача уже добавлена в урок.')
    else:
        next_order = (lesson.entries.aggregate(Max('order'))['order__max'] or 0) + 1
        LessonTask.objects.create(lesson=lesson, task=task, order=next_order)
        if not ajax:
            messages.success(request, 'Задача добавлена в урок.')
    if ajax:
        return _lesson_entries_payload(lesson)
    return redirect(_lesson_redirect(pk, request.POST))


@teacher_required
def lesson_quick_add_related_tasks(request, pk, task_id):
    lesson = get_object_or_404(Lesson, pk=pk, author=request.user)
    if request.method != 'POST':
        return redirect('lesson_detail', pk=pk)
    task = get_object_or_404(Task, pk=task_id, author=request.user)
    ajax = _is_ajax(request)
    related = list(
        task.related_tasks
        .filter(author=request.user)
        .select_related('bank', 'topic')
    )
    if not related:
        if ajax:
            return _lesson_entries_payload(lesson)
        messages.info(request, 'У задачи нет связанных задач.')
        return redirect(_lesson_redirect(pk, request.POST))
    tasks_to_add = [task] + related
    tasks_to_add.sort(
        key=lambda item: (
            task_number_sort_key(item.task_number or ''),
            item.pk,
        ),
    )
    existing = set(lesson.entries.values_list('task_id', flat=True))
    next_order = (lesson.entries.aggregate(Max('order'))['order__max'] or 0) + 1
    added = 0
    for related_task in tasks_to_add:
        if related_task.pk in existing:
            continue
        LessonTask.objects.create(
            lesson=lesson, task=related_task, order=next_order,
        )
        next_order += 1
        added += 1
    if ajax:
        return _lesson_entries_payload(lesson)
    if added:
        messages.success(request, f'Добавлено задач: {added}.')
    else:
        messages.info(request, 'Все связанные задачи уже добавлены в урок.')
    return redirect(_lesson_redirect(pk, request.POST))


@teacher_required
def lesson_edit(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk, author=request.user)
    form = LessonForm(request.POST or None, instance=lesson)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Урок обновлён.')
        return redirect('lesson_detail', pk=lesson.pk)
    return render(request, 'tasks/lesson_form.html', {'form': form, 'is_create': False, 'lesson': lesson})


@require_POST
@teacher_required
def lesson_mode_update(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk, author=request.user)
    mode = request.POST.get('mode')
    if mode in Lesson.Mode.values:
        lesson.mode = mode
        lesson.save(update_fields=['mode'])
        messages.success(request, 'Режим пробника обновлён.')
    return redirect('lesson_detail', pk=lesson.pk)


@teacher_required
def lesson_delete(request, pk):
    lesson = get_object_or_404(
        Lesson.objects.select_related('module__course'), pk=pk, author=request.user,
    )
    course = lesson.module.course if lesson.module_id else None
    if request.method == 'POST':
        if (
            course is not None
            and course.flat_modules
            and lesson.module.lessons.count() == 1
        ):
            lesson.module.delete()
            _reset_sequence_if_empty(CourseModule)
        else:
            lesson.delete()
        _reset_sequence_if_empty(Lesson)
        messages.success(request, 'Урок удалён.')
    if course is not None:
        return redirect('course_detail', pk=course.pk)
    return redirect('lesson_list')


@teacher_required
def lesson_remove_task(request, pk, task_id):
    lesson = get_object_or_404(Lesson, pk=pk, author=request.user)
    if request.method == 'POST':
        LessonTask.objects.filter(lesson=lesson, task_id=task_id).delete()
        if _is_ajax(request):
            return _lesson_entries_payload(lesson)
        messages.success(request, 'Задача удалена из урока.')
    return redirect(_lesson_redirect(pk, request.POST))


def _is_course_member(user, course):
    return course.class_groups.filter(students=user).exists()


def _get_exam_lesson(request, pk):
    lesson = get_object_or_404(
        Lesson.objects.select_related('module__course'), pk=pk,
    )
    course = lesson.module.course if lesson.module_id else None
    if course is None:
        raise Http404
    if (
        lesson.author_id != request.user.pk
        and not _is_course_member(request.user, course)
    ):
        raise Http404
    return lesson, course


def _lesson_latest_submissions(lesson, user):
    from assignments.models import Submission

    submissions = (
        Submission.objects
        .filter(lesson=lesson, student=user)
        .select_related('answer_option', 'task')
        .order_by('task_id', '-created_at')
    )
    latest = {}
    for submission in submissions:
        latest.setdefault(submission.task_id, submission)
    return latest


def _exam_gap_grid(task, task_index, gap_count):
    columns = 2
    is_task_25 = (
        task_index == 25
        or (task.task_number or '').startswith('25_')
    )
    rows_count = 10 if is_task_25 else 1
    rows_count = max(rows_count, (gap_count + columns - 1) // columns)
    rows = []
    number = 0
    for row_index in range(1, rows_count + 1):
        cells = []
        for _ in range(columns):
            number += 1
            cells.append({
                'number': number,
                'required': number <= gap_count,
            })
        rows.append({'number': row_index, 'cells': cells})
    return {'rows': rows, 'columns': list(range(1, columns + 1))}


def _is_exam_finished(lesson, user) -> bool:
    if lesson.mode != Lesson.Mode.EXAM or not user.is_authenticated:
        return False
    if lesson.author_id == user.pk:
        return False
    from assignments.models import ExamCompletion

    return ExamCompletion.objects.filter(
        lesson=lesson, student=user,
    ).exists()


def _mark_exam_finished(lesson, user) -> bool:
    if lesson.mode != Lesson.Mode.EXAM or not user.is_authenticated:
        return False
    if lesson.author_id == user.pk:
        return False
    from assignments.models import ExamCompletion

    _, created = ExamCompletion.objects.get_or_create(
        lesson=lesson, student=user,
    )
    return created


@login_required
def lesson_exam(request, pk):
    lesson, course = _get_exam_lesson(request, pk)
    tasks = lesson.tasks_ordered
    training = lesson.mode == Lesson.Mode.TRAINING
    is_author = lesson.author_id == request.user.pk
    preview = request.GET.get('preview') == '1' and is_author
    finished = _is_exam_finished(lesson, request.user)
    finished_view = finished and not preview
    view_only = preview or finished_view
    if not tasks:
        return render(request, 'tasks/lesson_exam.html', {
            'lesson': lesson,
            'course': course,
            'tasks': [],
            'task_count': 0,
            'preview': preview,
            'finished_view': finished_view,
            'training': training,
            'info_page': False,
            'has_attachments': False,
        })

    requested_task = _parse_id(request.GET.get('task'))
    info_page = (
        request.GET.get('info') == '1'
        or (requested_task is None and not training)
    )
    has_attachments = TaskAttachment.objects.filter(task__in=tasks).exists()

    task_index = requested_task or 1
    task_index = max(1, min(task_index, len(tasks)))

    if request.method == 'POST':
        task_id = _parse_id(request.POST.get('task_id'))
        target_index = next(
            (index for index, item in enumerate(tasks, start=1) if item.pk == task_id),
            None,
        )
        if target_index is None:
            raise Http404
        if finished_view:
            messages.warning(
                request, 'Экзамен уже завершён. Повторное решение недоступно.',
            )
            url = reverse('lesson_exam', args=[lesson.pk])
            return redirect(f'{url}?{urlencode({"task": target_index})}')
        if not preview:
            target_task = tasks[target_index - 1]
            from assignments.views import (
                _solve_gap_task,
                _solve_programming_task,
                _solve_text_task,
                consume_submission_token,
            )

            if not consume_submission_token(request, target_task):
                messages.warning(
                    request,
                    'Этот ответ уже отправлен. Обновите страницу, чтобы отправить новый.',
                )
                url = reverse('lesson_exam', args=[lesson.pk])
                return redirect(f'{url}?{urlencode({"task": target_index})}')
            if target_task.type == Task.Type.TEXT:
                _solve_text_task(request, None, target_task, lesson=lesson)
            elif target_task.type == Task.Type.PROGRAMMING:
                _solve_programming_task(request, None, target_task, lesson=lesson)
            else:
                _solve_gap_task(request, None, target_task, lesson=lesson)
        url = reverse('lesson_exam', args=[lesson.pk])
        params = {'task': target_index}
        if preview:
            params['preview'] = '1'
        else:
            params['saved'] = '1'
        return redirect(f'{url}?{urlencode(params)}')

    current_task = tasks[task_index - 1]
    if preview:
        latest_by_task = {}
    else:
        latest_by_task = _lesson_latest_submissions(lesson, request.user)
    answered_ids = set(latest_by_task)
    latest = latest_by_task.get(current_task.pk)
    task_states = {}
    for task_id, submission in latest_by_task.items():
        if submission.is_solved:
            task_states[task_id] = 'correct'
        elif submission.score > 0:
            task_states[task_id] = 'partial'
        else:
            task_states[task_id] = 'incorrect'
    latest_state = task_states.get(current_task.pk)

    gap_blocks = []
    gap_grid = None
    if current_task.type == Task.Type.GAP:
        from assignments.views import _gap_block_items

        gap_blocks = _gap_block_items(current_task)
        gap_grid = _exam_gap_grid(
            current_task, task_index, len(current_task.gap_blocks),
        )
        if latest:
            answers = latest.gap_answers or {}
            for row in gap_grid['rows']:
                for cell in row['cells']:
                    value = answers.get(str(cell['number']), '')
                    cell['answer'] = value
                    if training and value:
                        cell['state'] = (
                            'valid'
                            if current_task.is_gap_answer_correct(
                                cell['number'], value,
                            )
                            else 'invalid'
                        )

    from assignments.views import issue_submission_token

    return render(request, 'tasks/lesson_exam.html', {
        'lesson': lesson,
        'course': course,
        'tasks': tasks,
        'submission_token': (
            '' if view_only else issue_submission_token(request, current_task)
        ),
        'task_index': task_index,
        'task_count': len(tasks),
        'current_task': current_task,
        'latest': latest,
        'latest_state': latest_state,
        'task_states': task_states,
        'answered_count': len(answered_ids),
        'answered_ids': answered_ids,
        'prev_index': 1 if info_page else (task_index - 1 if task_index > 1 else None),
        'next_index': 1 if info_page else (task_index + 1 if task_index < len(tasks) else None),
        'gap_blocks': gap_blocks,
        'gap_grid': gap_grid,
        'saved': request.GET.get('saved') == '1',
        'preview': preview,
        'finished_view': finished_view,
        'training': training,
        'info_page': info_page,
        'has_attachments': has_attachments,
    })


@require_POST
@login_required
def lesson_exam_finish(request, pk):
    lesson, course = _get_exam_lesson(request, pk)
    if lesson.mode == Lesson.Mode.TRAINING:
        return redirect('course_learn', pk=course.pk)
    _mark_exam_finished(lesson, request.user)
    if lesson.author_id == request.user.pk:
        return redirect(f'{reverse("lesson_exam_result", args=[lesson.pk])}?preview=1')
    return redirect('lesson_exam_result', pk=lesson.pk)


@login_required
def lesson_exam_files(request, pk):
    lesson, _course = _get_exam_lesson(request, pk)
    attachments = list(
        TaskAttachment.objects.filter(task__in=lesson.tasks_ordered)
    )
    buffer = io.BytesIO()
    used_names = set()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for attachment in attachments:
            field = attachment.file
            if not field or not field.storage.exists(field.name):
                continue
            name = attachment.filename
            base, extension = os.path.splitext(name)
            candidate = name
            counter = 2
            while candidate in used_names:
                candidate = f'{base} ({counter}){extension}'
                counter += 1
            used_names.add(candidate)
            with field.open('rb') as source:
                archive.writestr(candidate, source.read())
    if not used_names:
        raise Http404
    response = HttpResponse(buffer.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="lesson-{lesson.pk}-files.zip"'
    return response


def _gap_answer_lines(values):
    lines = []
    for index in range(0, len(values), 2):
        pair = [value for value in values[index:index + 2] if value]
        if pair:
            lines.append(' '.join(pair))
    return lines


def _task_correct_answers(task):
    if task.type == Task.Type.TEXT:
        if task.answer_mode == Task.AnswerMode.CHOICE:
            return [
                option.text
                for option in task.answer_options.filter(is_correct=True)
            ]
        return [task.correct_answer] if task.correct_answer else []
    if task.type == Task.Type.GAP:
        return _gap_answer_lines([
            block.accepted_answers[0]
            for block in task.gap_blocks
            if block.accepted_answers
        ])
    return []


def _submission_user_answers(submission):
    if submission is None:
        return []
    if submission.answer_option_id:
        return [submission.answer_option.text]
    if submission.answer_text:
        return [submission.answer_text]
    if submission.gap_answers:
        values = [
            str(value)
            for _, value in sorted(
                submission.gap_answers.items(),
                key=lambda item: int(item[0]),
            )
        ]
        return _gap_answer_lines(values)
    if submission.code:
        return ['Код отправлен']
    return []


def _task_display_number(task, index):
    raw = (task.task_number or '').split('_', 1)[0].strip()
    return int(raw) if raw.isdigit() else index


@login_required
def lesson_exam_result(request, pk):
    lesson, course = _get_exam_lesson(request, pk)
    tasks = lesson.tasks_ordered
    preview = (
        request.GET.get('preview') == '1'
        and lesson.author_id == request.user.pk
    )
    if lesson.mode == Lesson.Mode.TRAINING and not preview:
        return redirect('course_learn', pk=course.pk)
    if lesson.mode == Lesson.Mode.EXAM and not preview:
        _mark_exam_finished(lesson, request.user)
    latest_by_task = _lesson_latest_submissions(lesson, request.user)
    rows = []
    total_score = 0
    for index, task in enumerate(tasks, start=1):
        submission = latest_by_task.get(task.pk)
        score = submission.score if submission else 0
        total_score += score
        solved = submission is not None and submission.is_solved
        rows.append({
            'index': index,
            'number': _task_display_number(task, index),
            'task': task,
            'submission': submission,
            'score': score,
            'solved': solved,
            'user_answers': _submission_user_answers(submission),
            'correct_answers': _task_correct_answers(task) if solved else [],
        })
    middle = (len(rows) + 1) // 2
    left_rows = [row for row in rows if row['number'] <= 16]
    right_rows = [row for row in rows if row['number'] > 16]
    if left_rows and right_rows:
        tables = [left_rows, right_rows]
    else:
        tables = [rows[:middle], rows[middle:]] if rows else []
    return render(request, 'tasks/lesson_exam_result.html', {
        'lesson': lesson,
        'course': course,
        'rows': rows,
        'tables': tables,
        'task_count': len(tasks),
        'answered_count': len(latest_by_task),
        'total_score': total_score,
        'max_score': sum(task.points for task in tasks),
        'preview': preview,
    })


@teacher_required
def course_list(request):
    courses = (
        Course.objects
        .filter(author=request.user)
        .prefetch_related('modules__lessons')
    )
    return render(request, 'tasks/course_list.html', {'courses': courses})


@teacher_required
def course_create(request):
    form = CourseForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        course = form.save(commit=False)
        course.author = request.user
        course.save()
        messages.success(request, 'Курс создан.')
        return redirect('course_detail', pk=course.pk)
    return render(request, 'tasks/course_form.html', {'form': form, 'is_create': True})


@teacher_required
def course_detail(request, pk):
    course = get_object_or_404(Course, pk=pk, author=request.user)
    modules = list(course.modules.prefetch_related(
        Prefetch('lessons', queryset=Lesson.objects.order_by('order', 'created_at'))
    ))
    items = []
    if course.flat_modules:
        for module in modules:
            lessons = list(module.lessons.all())
            if lessons:
                for lesson in lessons:
                    items.append({'module': module, 'lesson': lesson})
            else:
                items.append({'module': module, 'lesson': None})
    module_form = CourseModuleForm()
    if course.flat_modules:
        module_form.fields['title'].widget.attrs['placeholder'] = 'Название пробника'
        module_form.fields['description'].widget.attrs['placeholder'] = (
            'Описание пробника (необязательно)'
        )
    return render(request, 'tasks/course_detail.html', {
        'course': course,
        'modules': modules,
        'items': items,
        'module_form': module_form,
    })


@login_required
def course_learn(request, pk):
    course = get_object_or_404(Course, pk=pk)
    is_author = course.author_id == request.user.pk
    if not is_author and not _is_course_member(request.user, course):
        raise Http404
    modules = list(course.modules.prefetch_related(
        Prefetch(
            'lessons',
            queryset=(
                Lesson.objects
                .order_by('order', 'created_at')
                .prefetch_related(
                    Prefetch(
                        'entries',
                        queryset=(
                            LessonTask.objects
                            .select_related('task')
                            .order_by('order', 'id')
                        ),
                    )
                )
            ),
        )
    ))
    module_blocks = []
    all_tasks = []
    for module in modules:
        lesson_items = []
        for lesson in module.lessons.all():
            tasks = [entry.task for entry in lesson.entries.all()]
            all_tasks.extend(tasks)
            lesson_items.append({'lesson': lesson, 'tasks': tasks})
        module_blocks.append({'module': module, 'lessons': lesson_items})
    scores = {}
    solved_task_ids = set()
    if not is_author and all_tasks:
        from assignments.models import Submission

        submissions = (
            Submission.objects
            .filter(student=request.user, task__in=all_tasks)
            .filter(
                Q(lesson__module__course=course)
                | Q(assignment__class_group__course=course)
            )
        )
        for submission in submissions:
            if submission.is_solved:
                solved_task_ids.add(submission.task_id)
            if submission.score > scores.get(submission.task_id, 0):
                scores[submission.task_id] = submission.score
    for block in module_blocks:
        for item in block['lessons']:
            item['total_points'] = sum(task.points for task in item['tasks'])
            item['earned_points'] = sum(
                scores.get(task.pk, 0) for task in item['tasks']
            )
    unique_tasks = list({task.pk: task for task in all_tasks}.values())
    total_points = sum(task.points for task in unique_tasks)
    earned_points = sum(scores.get(task.pk, 0) for task in unique_tasks)
    progress_percent = (
        round(len(solved_task_ids) / len(unique_tasks) * 100)
        if unique_tasks else 0
    )
    continue_lesson = None
    for block in module_blocks:
        for item in block['lessons']:
            if any(task.pk not in solved_task_ids for task in item['tasks']):
                continue_lesson = item['lesson']
                break
        if continue_lesson is not None:
            break
    if continue_lesson is None:
        for block in module_blocks:
            if block['lessons']:
                continue_lesson = block['lessons'][0]['lesson']
                break
    return render(request, 'tasks/course_learn.html', {
        'course': course,
        'module_blocks': module_blocks,
        'is_author': is_author,
        'progress_percent': progress_percent,
        'earned_points': earned_points,
        'total_points': total_points,
        'total_tasks': len(unique_tasks),
        'continue_lesson': continue_lesson,
    })


@teacher_required
def course_edit(request, pk):
    course = get_object_or_404(Course, pk=pk, author=request.user)
    form = CourseForm(request.POST or None, instance=course)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Курс обновлён.')
        return redirect('course_detail', pk=course.pk)
    return render(request, 'tasks/course_form.html', {
        'form': form,
        'course': course,
        'is_create': False,
    })


@require_POST
@teacher_required
def course_content_update(request, pk):
    course = get_object_or_404(Course, pk=pk, author=request.user)
    module_ids = request.POST.getlist('module_id')
    titles = request.POST.getlist('title')
    if len(module_ids) != len(titles):
        messages.error(request, 'Не удалось сохранить содержание курса.')
        return redirect('course_detail', pk=course.pk)
    modules = {
        module.pk: module
        for module in course.modules.filter(pk__in=module_ids)
    }
    for index, (module_id, title) in enumerate(zip(module_ids, titles), start=1):
        module = modules.get(_parse_id(module_id))
        title = title.strip()
        if module is None or not title:
            continue
        module.title = title
        module.order = index
        module.save(update_fields=['title', 'order'])
        if course.flat_modules:
            lesson = module.lessons.first()
            if lesson is not None:
                lesson.title = title
                lesson.save(update_fields=['title'])
    messages.success(request, 'Содержание курса обновлено.')
    return redirect('course_detail', pk=course.pk)


@teacher_required
def course_delete(request, pk):
    course = get_object_or_404(Course, pk=pk, author=request.user)
    if request.method == 'POST':
        course.delete()
        _reset_sequence_if_empty(Course)
        _reset_sequence_if_empty(CourseModule)
        _reset_sequence_if_empty(Lesson)
        messages.success(request, 'Курс удалён.')
    return redirect('course_list')


@teacher_required
def module_create(request, pk):
    course = get_object_or_404(Course, pk=pk, author=request.user)
    if request.method == 'POST':
        form = CourseModuleForm(request.POST)
        if form.is_valid():
            module = form.save(commit=False)
            module.course = course
            module.order = (
                course.modules.aggregate(Max('order'))['order__max'] or 0
            ) + 1
            module.save()
            lesson = None
            if course.flat_modules:
                lesson = Lesson.objects.create(
                    module=module,
                    title=module.title,
                    description=module.description,
                    author=request.user,
                    order=1,
                )
                messages.success(request, 'Пробник добавлен.')
            else:
                messages.success(request, 'Модуль добавлен.')
            if lesson is not None:
                return redirect('lesson_detail', pk=lesson.pk)
        else:
            messages.error(request, 'Не удалось добавить модуль. Проверьте название и дату.')
    return redirect('course_detail', pk=course.pk)


@teacher_required
def module_edit(request, pk):
    module = get_object_or_404(CourseModule, pk=pk, course__author=request.user)
    form = CourseModuleForm(request.POST or None, instance=module)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Модуль обновлён.')
        return redirect('course_detail', pk=module.course_id)
    return render(request, 'tasks/module_form.html', {
        'form': form,
        'module': module,
        'course': module.course,
    })


@teacher_required
def module_delete(request, pk):
    module = get_object_or_404(CourseModule, pk=pk, course__author=request.user)
    course_id = module.course_id
    if request.method == 'POST':
        module.delete()
        _reset_sequence_if_empty(CourseModule)
        _reset_sequence_if_empty(Lesson)
        messages.success(request, 'Модуль удалён.')
    return redirect('course_detail', pk=course_id)


@teacher_required
def module_lesson_create(request, pk):
    module = get_object_or_404(CourseModule, pk=pk, course__author=request.user)
    if request.method == 'POST':
        form = LessonForm(request.POST)
        if form.is_valid():
            lesson = form.save(commit=False)
            lesson.module = module
            lesson.author = request.user
            lesson.order = (
                module.lessons.aggregate(Max('order'))['order__max'] or 0
            ) + 1
            lesson.save()
            messages.success(request, 'Урок добавлен.')
        else:
            messages.error(request, 'Укажите название урока.')
    return redirect('course_detail', pk=module.course_id)
