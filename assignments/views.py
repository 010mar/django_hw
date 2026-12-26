import re
import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, IntegerField, OuterRef, Prefetch, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.decorators import teacher_required
from sandbox.runner import get_runner
from tasks.models import Course, Lesson, LessonTask, Task, TaskBlock

from .forms import AssignmentForm, ClassForm
from .models import Assignment, ClassGroup, Submission


def _visible_assignments(user):
    groups = user.class_groups.all()
    return (
        Assignment.objects
        .filter(Q(students=user) | Q(class_group__in=groups))
        .distinct()
    )


def _with_attempt_numbers(queryset):
    attempt_counts = (
        Submission.objects
        .filter(
            assignment=OuterRef('assignment'),
            task=OuterRef('task'),
            student=OuterRef('student'),
            created_at__lte=OuterRef('created_at'),
        )
        .values('assignment')
        .annotate(total=Count('pk'))
        .values('total')
    )
    return queryset.annotate(
        attempt_no=Subquery(attempt_counts, output_field=IntegerField())
    )


def _decorate_submitters(submissions):
    palette = ['#4f6f5b', '#2f6d8c', '#6b5b95', '#8c5b5b', '#557a8c']
    for submission in submissions:
        name = submission.student.get_full_name() or submission.student.username
        parts = [part for part in name.split() if part]
        submission.initials = ''.join(part[0].upper() for part in parts[:2]) or '?'
        submission.avatar_color = palette[submission.student_id % len(palette)]
    return submissions


def _student_search_filter(query, prefix=''):
    query = query.strip()
    lookup = query.lstrip('#').strip()
    if lookup.lower().startswith('id:'):
        raw_id = lookup[3:].strip()
        if raw_id.isdigit():
            return Q(**{f'{prefix}pk': int(raw_id)})
    filters = (
        Q(**{f'{prefix}first_name__icontains': query})
        | Q(**{f'{prefix}last_name__icontains': query})
        | Q(**{f'{prefix}username__icontains': query})
        | Q(**{f'{prefix}email__icontains': query})
    )
    if lookup.isdigit():
        filters |= Q(**{f'{prefix}pk': int(lookup)})
    return filters


def _find_course_lesson_task(course, task_id):
    for module in _class_course_modules(course):
        for lesson in module.lessons.all():
            tasks = [entry.task for entry in lesson.entries.all()]
            for index, task in enumerate(tasks, start=1):
                if task.pk == task_id:
                    return lesson, task, index
    return None, None, 0


@teacher_required
def class_list(request):
    classes = (
        ClassGroup.objects
        .filter(teacher=request.user)
        .select_related('course')
        .prefetch_related('students')
    )
    return render(request, 'assignments/class_list.html', {'classes': classes})


@teacher_required
def class_create(request):
    initial = {}
    course_id = request.GET.get('course')
    if course_id and course_id.isdigit():
        course = Course.objects.filter(pk=course_id, author=request.user).first()
        if course:
            initial['course'] = course
    form = ClassForm(request.POST or None, teacher=request.user, initial=initial)
    if request.method == 'POST' and form.is_valid():
        class_group = form.save(commit=False)
        class_group.teacher = request.user
        class_group.save()
        messages.success(request, 'Класс создан. Теперь добавьте учеников.')
        return redirect('class_detail', pk=class_group.pk)
    return render(request, 'assignments/class_form.html', {'form': form, 'is_create': True})


def _class_course_modules(course):
    if course is None:
        return []
    return list(
        course.modules
        .order_by('order', 'id')
        .prefetch_related(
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
                                .select_related('task', 'task__topic')
                                .order_by('order', 'id')
                            ),
                        )
                    )
                ),
            )
        )
    )


@teacher_required
def class_detail(request, pk):
    class_group = get_object_or_404(
        ClassGroup.objects.select_related('course'), pk=pk, teacher=request.user,
    )
    if request.method == 'POST':
        form = ClassForm(request.POST, instance=class_group, teacher=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Класс обновлён.')
            return redirect(
                f'{reverse("class_detail", args=[class_group.pk])}?tab=settings'
            )
    else:
        form = ClassForm(instance=class_group, teacher=request.user)
    active_tab = 'settings' if request.method == 'POST' else request.GET.get('tab', 'grades')
    if active_tab not in ('settings', 'grades', 'students'):
        active_tab = 'grades'
    students = list(
        class_group.students.order_by('last_name', 'first_name', 'username')
    )
    module_rows = []
    for module_number, module in enumerate(
        _class_course_modules(class_group.course), start=1,
    ):
        lesson_rows = []
        for lesson_number, lesson in enumerate(module.lessons.all(), start=1):
            lesson_rows.append({
                'number': f'{module_number}.{lesson_number}',
                'lesson': lesson,
                'tasks': [entry.task for entry in lesson.entries.all()],
            })
        module_rows.append({
            'number': module_number,
            'module': module,
            'lessons': lesson_rows,
        })
    invite_url = request.build_absolute_uri(f'/classes/join/{class_group.invite_token}/')
    return render(request, 'assignments/class_detail.html', {
        'class_group': class_group,
        'form': form,
        'invite_url': invite_url,
        'students': students,
        'module_rows': module_rows,
        'active_tab': active_tab,
    })


@teacher_required
def class_task_submissions(request, pk, lesson_id, task_id):
    class_group = get_object_or_404(
        ClassGroup.objects.select_related('course'), pk=pk, teacher=request.user,
    )
    lesson = get_object_or_404(
        Lesson.objects.select_related('module__course'),
        pk=lesson_id,
        module__course=class_group.course,
    )
    tasks = [
        entry.task
        for entry in (
            lesson.entries.select_related('task', 'task__topic')
            .order_by('order', 'id')
        )
    ]
    task = next((item for item in tasks if item.pk == task_id), None)
    if task is None:
        raise Http404
    task_index = tasks.index(task)
    submissions = (
        Submission.objects
        .filter(task=task, student__in=class_group.students.all())
        .filter(Q(lesson=lesson) | Q(assignment__class_group=class_group))
        .select_related('student', 'answer_option')
        .order_by('-created_at')
    )
    query = request.GET.get('q', '').strip()
    if query:
        submissions = submissions.filter(
            _student_search_filter(query, prefix='student__'),
        )
    submissions = list(submissions)
    _decorate_submitters(submissions)
    return render(request, 'assignments/class_task_submissions.html', {
        'class_group': class_group,
        'lesson': lesson,
        'task': task,
        'tasks': tasks,
        'task_index': task_index + 1,
        'prev_task': tasks[task_index - 1] if task_index > 0 else None,
        'next_task': tasks[task_index + 1] if task_index + 1 < len(tasks) else None,
        'submissions': submissions,
        'query': query,
    })


@teacher_required
def class_gradebook(request, pk):
    class_group = get_object_or_404(
        ClassGroup.objects.select_related('course'), pk=pk, teacher=request.user,
    )
    lesson_blocks = []
    all_tasks = []
    if class_group.course is not None:
        seen = set()
        for module in _class_course_modules(class_group.course):
            for lesson in module.lessons.all():
                lesson_tasks = [entry.task for entry in lesson.entries.all()]
                lesson_blocks.append({'lesson': lesson, 'tasks': lesson_tasks})
                for task in lesson_tasks:
                    if task.pk in seen:
                        continue
                    seen.add(task.pk)
                    all_tasks.append(task)
    student_qs = class_group.students.all()
    query = request.GET.get('q', '').strip()
    if query:
        student_qs = student_qs.filter(_student_search_filter(query))
    students = list(
        student_qs.order_by('last_name', 'first_name', 'username')
    )
    results = {}
    if all_tasks and students:
        submissions = (
            Submission.objects
            .filter(student__in=students, task__in=all_tasks)
            .filter(
                Q(lesson__module__course=class_group.course)
                | Q(assignment__class_group=class_group)
            )
            .select_related('task')
            .order_by('created_at')
        )
        for submission in submissions:
            info = results.setdefault(
                (submission.student_id, submission.task_id),
                {'solved': False, 'score': Decimal('0')},
            )
            if submission.is_solved:
                info['solved'] = True
            if submission.score > info['score']:
                info['score'] = submission.score
    student_rows = []
    for student in students:
        total = Decimal('0')
        lesson_cells = []
        for block in lesson_blocks:
            cells = []
            for task in block['tasks']:
                info = results.get((student.pk, task.pk))
                if info is None:
                    state = 'none'
                elif info['solved']:
                    state = 'solved'
                elif info['score'] > 0:
                    state = 'partial'
                else:
                    state = 'failed'
                score = info['score'] if info is not None else Decimal('0')
                if info is not None:
                    total += score
                cells.append({
                    'lesson': block['lesson'],
                    'task': task,
                    'state': state,
                    'score': score,
                })
            lesson_cells.append(cells)
        student_rows.append({
            'student': student,
            'total': total,
            'lessons': lesson_cells,
        })
    sort = request.GET.get('sort', 'total')
    if sort == 'name':
        student_rows.sort(
            key=lambda row: (
                row['student'].last_name.lower(),
                row['student'].first_name.lower(),
                row['student'].username.lower(),
            )
        )
    elif sort == 'id':
        student_rows.sort(key=lambda row: row['student'].pk)
    else:
        student_rows.sort(key=lambda row: row['total'], reverse=True)
    max_total = sum(task.points for task in all_tasks)
    task_count = sum(len(block['tasks']) for block in lesson_blocks)
    return render(request, 'assignments/class_gradebook.html', {
        'class_group': class_group,
        'lesson_blocks': lesson_blocks,
        'student_rows': student_rows,
        'max_total': max_total,
        'task_count': task_count,
        'table_min_width': 294 + task_count * 38,
        'query': query,
        'sort': sort,
    })


@teacher_required
def class_gradebook_submissions(request, pk, student_id, task_id):
    class_group = get_object_or_404(
        ClassGroup.objects.select_related('course'), pk=pk, teacher=request.user,
    )
    student = get_object_or_404(class_group.students.all(), pk=student_id)
    lesson, task, task_index = _find_course_lesson_task(
        class_group.course, task_id,
    )
    if task is None:
        raise Http404
    submissions = list(
        Submission.objects
        .filter(task=task, student=student)
        .filter(
            Q(lesson__module__course=class_group.course)
            | Q(assignment__class_group=class_group)
        )
        .select_related('student', 'answer_option')
        .order_by('-created_at')
    )
    _decorate_submitters(submissions)
    return render(request, 'assignments/_task_submissions_modal.html', {
        'class_group': class_group,
        'lesson': lesson,
        'task': task,
        'task_index': task_index,
        'student': student,
        'submissions': submissions,
    })


@require_POST
@teacher_required
def class_add_student(request, pk):
    class_group = get_object_or_404(ClassGroup, pk=pk, teacher=request.user)
    username = request.POST.get('username', '').strip()
    if not username:
        messages.error(request, 'Введите логин ученика.')
        return redirect('class_detail', pk=class_group.pk)
    User = get_user_model()
    try:
        student = User.objects.get(username=username, role=User.Role.STUDENT)
    except User.DoesNotExist:
        messages.error(request, f'Ученик с логином «{username}» не найден.')
        return redirect('class_detail', pk=class_group.pk)
    if class_group.students.filter(pk=student.pk).exists():
        messages.warning(request, f'{student.username} уже в этом классе.')
    else:
        class_group.students.add(student)
        messages.success(request, f'{student.username} добавлен в класс.')
    return redirect('class_detail', pk=class_group.pk)


@require_POST
@teacher_required
def class_remove_student(request, pk, user_id):
    class_group = get_object_or_404(ClassGroup, pk=pk, teacher=request.user)
    class_group.students.remove(user_id)
    messages.success(request, 'Ученик удалён из класса.')
    return redirect('class_detail', pk=class_group.pk)


def _class_join_redirect(class_group):
    if class_group.course_id:
        return redirect('course_learn', pk=class_group.course_id)
    return redirect('my_assignments')


def class_join(request, token):
    from django.contrib.auth.views import redirect_to_login

    from .invites import (
        PENDING_CLASS_INVITE_SESSION_KEY,
        PENDING_CLASS_INVITE_USER_FIELD,
        clear_pending_class_invite,
        consume_pending_class_invite,
    )

    class_group = get_object_or_404(
        ClassGroup.objects.select_related('course'), invite_token=token,
    )
    if class_group.invite_is_expired:
        if request.session.get(
            PENDING_CLASS_INVITE_SESSION_KEY,
        ) == str(token):
            request.session.pop(PENDING_CLASS_INVITE_SESSION_KEY, None)
        if (
            request.user.is_authenticated
            and str(
                getattr(request.user, PENDING_CLASS_INVITE_USER_FIELD, '') or '',
            ) == str(token)
        ):
            clear_pending_class_invite(request)
        return render(
            request,
            'assignments/class_join_expired.html',
            {'class_group': class_group},
            status=410,
        )
    if not request.user.is_authenticated:
        request.session[PENDING_CLASS_INVITE_SESSION_KEY] = str(token)
        return redirect_to_login(request.get_full_path())
    user = request.user
    if not user.is_student:
        messages.error(request, 'Только ученик может вступить в класс.')
        return redirect('home')
    if request.method != 'POST':
        pending_matches = (
            request.session.get(PENDING_CLASS_INVITE_SESSION_KEY) == str(token)
            or str(getattr(user, PENDING_CLASS_INVITE_USER_FIELD, '') or '') == str(token)
        )
        if pending_matches:
            consume_pending_class_invite(request)
            return _class_join_redirect(class_group)
        if class_group.students.filter(pk=user.pk).exists():
            messages.info(request, f'Вы уже в классе «{class_group.title}».')
            return _class_join_redirect(class_group)
        return render(request, 'assignments/class_join_confirm.html', {
            'class_group': class_group,
        })
    if class_group.students.filter(pk=user.pk).exists():
        messages.info(request, f'Вы уже в классе «{class_group.title}».')
    else:
        class_group.students.add(user)
        messages.success(request, f'Вы вступили в класс «{class_group.title}».')
    if (
        request.session.get(PENDING_CLASS_INVITE_SESSION_KEY) == str(token)
        or str(getattr(user, PENDING_CLASS_INVITE_USER_FIELD, '') or '') == str(token)
    ):
        clear_pending_class_invite(request)
    return _class_join_redirect(class_group)


@require_POST
@teacher_required
def class_regenerate_invite(request, pk):
    class_group = get_object_or_404(ClassGroup, pk=pk, teacher=request.user)
    class_group.regenerate_invite()
    messages.success(request, 'Ссылка-приглашение обновлена.')
    return redirect(
        f'{reverse("class_detail", args=[class_group.pk])}?tab=students'
    )


@teacher_required
def class_delete(request, pk):
    class_group = get_object_or_404(ClassGroup, pk=pk, teacher=request.user)
    if request.method == 'POST':
        class_group.delete()
        messages.success(request, 'Класс удалён.')
    return redirect('class_list')


@teacher_required
def assignment_list(request):
    assignments = (
        Assignment.objects
        .filter(author=request.user)
        .select_related('class_group')
        .prefetch_related('tasks', 'students', 'class_group__students')
    )
    return render(request, 'assignments/assignment_list.html', {'assignments': assignments})


@teacher_required
def assignment_create(request):
    form = AssignmentForm(request.POST or None, author=request.user)
    if request.method == 'POST' and form.is_valid():
        assignment = form.save(commit=False)
        assignment.author = request.user
        assignment.save()
        tasks = set(form.cleaned_data['tasks'])
        lesson = form.cleaned_data.get('lesson')
        if lesson:
            tasks.update(lesson.tasks_ordered)
        assignment.tasks.set(tasks)
        assignment.students.set(form.cleaned_data['students'])
        messages.success(request, 'Задание создано.')
        return redirect('assignment_detail', pk=assignment.pk)
    return render(request, 'assignments/assignment_form.html', {'form': form, 'is_create': True})


@teacher_required
def assignment_detail(request, pk):
    assignment = get_object_or_404(
        Assignment.objects.select_related('class_group').prefetch_related(
            'tasks', 'class_group__students',
        ),
        pk=pk,
        author=request.user,
    )
    latest = {}
    for sub in (
        Submission.objects
        .filter(assignment=assignment)
        .select_related('student', 'task')
        .order_by('-created_at')
    ):
        latest.setdefault(sub.student_id, {})
        latest[sub.student_id].setdefault(sub.task_id, sub)
    students = assignment.effective_students
    tasks = assignment.tasks_ordered
    return render(request, 'assignments/assignment_detail.html', {
        'assignment': assignment,
        'students': students,
        'tasks': tasks,
        'latest': latest,
    })


@teacher_required
def assignment_delete(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk, author=request.user)
    if request.method == 'POST':
        assignment.delete()
        messages.success(request, 'Задание удалено.')
    return redirect('assignment_list')


@teacher_required
def assignment_grade(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk, author=request.user)
    submissions = _with_attempt_numbers(
        Submission.objects
        .filter(assignment=assignment, status=Submission.Status.PENDING)
        .select_related('student', 'task')
    ).order_by('-created_at')
    return render(request, 'assignments/assignment_grade.html', {
        'assignment': assignment,
        'submissions': submissions,
    })


@teacher_required
def grade_submission(request, submission_id):
    submission = get_object_or_404(
        Submission, pk=submission_id, assignment__author=request.user,
    )
    action = request.POST.get('action')
    if request.method == 'POST' and action in ('accepted', 'rejected'):
        submission.status = Submission.Status.ACCEPTED if action == 'accepted' else Submission.Status.REJECTED
        submission.graded_by = request.user
        submission.save(update_fields=['status', 'graded_by'])
        messages.success(request, 'Оценка сохранена.')
    return redirect('assignment_grade', pk=submission.assignment_id)


@login_required
def my_assignments(request):
    assignments = list(
        _visible_assignments(request.user).prefetch_related('tasks')
    )
    solved_rows = (
        Submission.objects
        .filter(
            assignment__in=assignments,
            student=request.user,
            status__in=Submission.SOLVED_STATUSES,
        )
        .values('assignment_id')
        .annotate(solved=Count('task_id', distinct=True))
    )
    solved_map = {row['assignment_id']: row['solved'] for row in solved_rows}
    progress = {
        assignment.pk: {
            'solved': solved_map.get(assignment.pk, 0),
            'total': assignment.tasks.count(),
        }
        for assignment in assignments
    }
    return render(request, 'assignments/my_assignments.html', {
        'assignments': assignments,
        'progress': progress,
    })


SUBMISSION_TOKENS_SESSION_KEY = 'submission_tokens'
SUBMISSION_TOKENS_LIMIT = 20


def issue_submission_token(request, task):
    tokens = request.session.get(SUBMISSION_TOKENS_SESSION_KEY) or {}
    token = uuid.uuid4().hex
    tokens[token] = task.pk
    for stale in list(tokens)[:-SUBMISSION_TOKENS_LIMIT]:
        tokens.pop(stale, None)
    request.session[SUBMISSION_TOKENS_SESSION_KEY] = tokens
    return token


def consume_submission_token(request, task):
    token = (request.POST.get('submission_token') or '').strip()
    if not token:
        return True
    tokens = request.session.get(SUBMISSION_TOKENS_SESSION_KEY) or {}
    expected_task_id = tokens.pop(token, None)
    if expected_task_id is None:
        return False
    request.session[SUBMISSION_TOKENS_SESSION_KEY] = tokens
    return expected_task_id == task.pk


@login_required
def assignment_solve(request, pk):
    assignment = get_object_or_404(_visible_assignments(request.user), pk=pk)
    submissions = {
        s.task_id: s
        for s in Submission.objects
        .filter(assignment=assignment, student=request.user)
        .select_related('task', 'answer_option')
        .order_by('task_id', '-created_at')
    }
    return render(request, 'assignments/assignment_solve.html', {
        'assignment': assignment,
        'tasks': assignment.tasks_ordered,
        'submissions': submissions,
    })


@login_required
def solve_task(request, assignment_id, task_id):
    assignment = get_object_or_404(_visible_assignments(request.user), pk=assignment_id)
    task = get_object_or_404(Task, pk=task_id, assignments=assignment)
    history = list(
        _with_attempt_numbers(
            Submission.objects.filter(
                assignment=assignment, task=task, student=request.user,
            ).select_related('answer_option')
        ).order_by('-created_at')[:5]
    )
    latest = history[0] if history else None

    if request.method == 'POST':
        if not consume_submission_token(request, task):
            messages.warning(
                request,
                'Этот ответ уже отправлен. Обновите страницу, чтобы отправить новый.',
            )
            return redirect('solve_task', assignment_id=assignment.pk, task_id=task.pk)
        if task.type == Task.Type.TEXT:
            submission = _solve_text_task(request, assignment, task)
        elif task.type == Task.Type.PROGRAMMING:
            submission = _solve_programming_task(request, assignment, task)
        else:
            submission = _solve_gap_task(request, assignment, task)
        messages.info(request, f'Результат: {submission.get_status_display()}')
        return redirect('solve_task', assignment_id=assignment.pk, task_id=task.pk)

    gap_blocks = _gap_block_items(task)
    gap_grid = _gap_grid(gap_blocks)
    _decorate_gap_grid(gap_grid, task, latest)
    context = {
        'assignment': assignment,
        'task': task,
        'latest': latest,
        'history': history,
        'gap_blocks': gap_blocks,
        'gap_grid': gap_grid,
        'submission_token': issue_submission_token(request, task),
    }
    return render(request, 'assignments/solve_task.html', context)


@teacher_required
def task_preview(request, task_id):
    task = get_object_or_404(Task, pk=task_id, author=request.user)
    gap_blocks = _gap_block_items(task)
    return render(request, 'assignments/solve_task.html', {
        'preview': True,
        'task': task,
        'latest': None,
        'history': [],
        'gap_blocks': gap_blocks,
        'gap_grid': _gap_grid(gap_blocks),
    })


def _gap_block_items(task):
    items = []
    number = 0
    for block in task.blocks.all():
        if block.kind == TaskBlock.Kind.GAP:
            number += 1
            items.append({'block': block, 'number': number})
        else:
            items.append({'block': block, 'number': None})
    return items


BR_TAG_PATTERN = re.compile(r'<br\s*/?>', re.IGNORECASE)


def _gap_grid(items):
    rows = []
    current = []
    for item in items:
        block = item['block']
        if block.kind == TaskBlock.Kind.TEXT:
            if current and BR_TAG_PATTERN.search(block.text or ''):
                rows.append(current)
                current = []
        else:
            current.append(item)
    if current:
        rows.append(current)

    columns = max((len(row) for row in rows), default=0)
    grid_rows = []
    for number, row in enumerate(rows, start=1):
        cells = list(row) + [None] * (columns - len(row))
        grid_rows.append({'number': number, 'cells': cells})
    return {'rows': grid_rows, 'columns': list(range(1, columns + 1))}


def _decorate_gap_grid(grid, task, latest):
    if not latest or not task.show_cell_results:
        return
    answers = latest.gap_answers or {}
    for row in grid['rows']:
        for cell in row['cells']:
            if not cell:
                continue
            value = answers.get(str(cell['number']), '')
            cell['answer'] = value
            cell['state'] = (
                'valid'
                if value and task.is_gap_answer_correct(cell['number'], value)
                else 'invalid'
            )


def _round_score(value):
    return Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _full_score(task):
    return _round_score(task.points)


def _solve_text_task(request, assignment, task, lesson=None):
    if task.answer_mode == Task.AnswerMode.CHOICE:
        option_id = request.POST.get('answer_option')
        option = get_object_or_404(task.answer_options, pk=option_id)
        is_correct = option.is_correct
        return Submission.objects.create(
            assignment=assignment, lesson=lesson, task=task, student=request.user,
            answer_option=option,
            status=Submission.Status.CORRECT if is_correct else Submission.Status.INCORRECT,
            score=_full_score(task) if is_correct else 0,
        )
    answer_text = request.POST.get('answer_text', '')
    is_correct = task.is_short_answer_correct(answer_text)
    return Submission.objects.create(
        assignment=assignment, lesson=lesson, task=task, student=request.user,
        answer_text=answer_text,
        status=Submission.Status.CORRECT if is_correct else Submission.Status.INCORRECT,
        score=_full_score(task) if is_correct else 0,
    )


def _solve_programming_task(request, assignment, task, lesson=None):
    code = request.POST.get('code', '')
    tests = list(task.test_cases.all().order_by('order', 'id'))
    if not tests:
        return Submission.objects.create(
            assignment=assignment, lesson=lesson, task=task, student=request.user,
            code=code, status=Submission.Status.WA,
            details='У задачи не настроены тесты. Обратитесь к учителю.',
        )
    runner = get_runner()
    details_lines = []
    final_verdict = Submission.Status.OK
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
            details_lines.append(f'Тест {label}: OK')
        elif result.verdict == 'tle':
            final_verdict = Submission.Status.TLE
            details_lines.append(f'Тест {label}: превышено время')
            break
        elif result.verdict == 're':
            final_verdict = Submission.Status.RE
            details_lines.append(f'Тест {label}: ошибка выполнения\n{result.details}')
            break
        elif result.verdict == 'ce':
            final_verdict = Submission.Status.CE
            details_lines.append(f'Ошибка компиляции\n{result.details}')
            break
        else:
            final_verdict = Submission.Status.WA
            details_lines.append(f'Тест {label}: неправильный ответ')
            if test.is_public:
                details_lines.append(result.details)
            break
    return Submission.objects.create(
        assignment=assignment, lesson=lesson, task=task, student=request.user,
        code=code, status=final_verdict, details='\n'.join(details_lines),
        score=_full_score(task) if final_verdict == Submission.Status.OK else 0,
    )


def _solve_gap_task(request, assignment, task, lesson=None):
    gap_blocks = list(task.blocks.filter(kind=TaskBlock.Kind.GAP))
    answers = {}
    details = []
    correct_count = 0
    for index, gap in enumerate(gap_blocks, start=1):
        value = request.POST.get(f'gap_{index}', '')
        answers[str(index)] = value
        is_correct = gap.is_correct(value, case_sensitive=task.case_sensitive)
        if is_correct:
            correct_count += 1
        if task.show_cell_results:
            details.append(f'Пропуск {index}: {"верно" if is_correct else "неверно"}')
    gap_count = len(gap_blocks)
    all_correct = bool(gap_blocks) and correct_count == gap_count
    per_cell_scoring = task.score_by_cells or (
        gap_count > 1 and task.points == gap_count
    )
    if per_cell_scoring and gap_blocks:
        score = _round_score(Decimal(task.points) * correct_count / gap_count)
    else:
        score = _full_score(task) if all_correct else 0
    return Submission.objects.create(
        assignment=assignment, lesson=lesson, task=task, student=request.user,
        gap_answers=answers,
        status=Submission.Status.CORRECT if all_correct else Submission.Status.INCORRECT,
        details='\n'.join(details),
        score=score,
    )
