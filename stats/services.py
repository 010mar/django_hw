from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from assignments.models import ClassGroup, Submission
from assignments.views import _visible_assignments
from tasks.models import Course, CourseModule, LessonTask, Task

TOPIC_COUNT = 27

RATING_PERIODS = (
    ('day', 'Сутки', 1),
    ('week', 'Неделя', 7),
    ('two_weeks', '2 недели', 14),
    ('month', 'Месяц', 30),
)
DEFAULT_RATING_PERIOD = 'week'
RATING_PERIOD_MAP = {
    key: {'key': key, 'label': label, 'days': days}
    for key, label, days in RATING_PERIODS
}


def _course_condition(course):
    return (
        Q(lesson__module__course=course)
        | Q(assignment__class_group__course=course)
        | Q(assignment__lesson__module__course=course)
    )


def student_courses(student):
    return (
        Course.objects
        .filter(
            Q(class_groups__students=student)
            | Q(modules__lessons__submissions__student=student)
        )
        .distinct()
    )


def _course_tasks_condition(courses):
    return (
        Q(lesson_entries__lesson__module__course__in=courses)
        | Q(assignments__lesson__module__course__in=courses)
        | Q(assignments__class_group__course__in=courses)
    )


def _chart_students(course) -> set:
    if course is not None:
        students = set(
            course.class_groups.values_list('students__pk', flat=True),
        )
        students.update(
            Submission.objects
            .filter(_course_condition(course))
            .values_list('student_id', flat=True),
        )
    else:
        students = set(
            get_user_model().objects
            .filter(role='student')
            .values_list('pk', flat=True),
        )
    students.discard(None)
    return students


def _topic_averages(course) -> dict:
    students = _chart_students(course)
    if not students:
        return {'count': 0, 'attempts': {}, 'solved': {}, 'max': 0}

    submissions = Submission.objects.filter(student_id__in=students)
    if course is not None:
        submissions = submissions.filter(_course_condition(course))

    rows = (
        submissions
        .values('student_id', 'task_id', 'task__topic__order')
        .annotate(
            attempts=Count('pk'),
            correct=Count(
                'pk', filter=Q(status__in=Submission.SOLVED_STATUSES),
            ),
        )
    )
    attempts = {}
    solved = {}
    max_number = 0
    for row in rows:
        number = row['task__topic__order']
        if not number:
            continue
        max_number = max(max_number, number)
        attempts[number] = attempts.get(number, 0) + row['attempts']
        if row['correct']:
            solved[number] = solved.get(number, 0) + 1
    return {
        'count': len(students),
        'attempts': attempts,
        'solved': solved,
        'max': max_number,
    }


def task_results_chart(student, course=None) -> dict:
    submissions = Submission.objects.filter(student=student)
    if course is not None:
        submissions = submissions.filter(_course_condition(course))
        courses = Course.objects.filter(pk=course.pk)
    else:
        courses = student_courses(student)

    tasks = (
        Task.objects
        .filter(
            _course_tasks_condition(courses)
            | Q(pk__in=submissions.values('task_id'))
        )
        .select_related('topic')
        .distinct()
    )

    counts = {
        row['task_id']: row
        for row in submissions
        .values('task_id')
        .annotate(
            attempts=Count('pk'),
            correct=Count(
                'pk', filter=Q(status__in=Submission.SOLVED_STATUSES),
            ),
        )
    }

    attempts_by_topic = {}
    solved_by_topic = {}
    max_number = TOPIC_COUNT
    for task in tasks:
        if task.topic is None or task.topic.order < 1:
            continue
        number = task.topic.order
        max_number = max(max_number, number)
        row = counts.get(task.pk, {})
        attempts_by_topic[number] = (
            attempts_by_topic.get(number, 0) + row.get('attempts', 0)
        )
        if row.get('correct', 0):
            solved_by_topic[number] = solved_by_topic.get(number, 0) + 1

    averages = _topic_averages(course)
    max_number = max(max_number, averages['max'])
    numbers = list(range(1, max_number + 1))
    student_count = averages['count']
    if student_count:
        attempts_avg = [
            round(averages['attempts'].get(number, 0) / student_count, 2)
            for number in numbers
        ]
        solved_avg = [
            round(averages['solved'].get(number, 0) / student_count, 2)
            for number in numbers
        ]
    else:
        attempts_avg = [0 for number in numbers]
        solved_avg = [0 for number in numbers]

    return {
        'labels': numbers,
        'attempts': [attempts_by_topic.get(number, 0) for number in numbers],
        'solved': [solved_by_topic.get(number, 0) for number in numbers],
        'attempts_avg': attempts_avg,
        'solved_avg': solved_avg,
    }


def solved_counts_by_day(student, course=None) -> dict:
    submissions = Submission.objects.filter(
        student=student, status__in=Submission.SOLVED_STATUSES,
    )
    if course is not None:
        submissions = submissions.filter(_course_condition(course))
    rows = (
        submissions
        .annotate(
            day=TruncDate(
                'created_at', tzinfo=timezone.get_current_timezone(),
            )
        )
        .values('day')
        .annotate(total=Count('pk'))
    )
    return {row['day']: row['total'] for row in rows}


def activity_streaks(counts: dict) -> dict:
    today = timezone.localdate()
    days = sorted(
        day for day, total in counts.items()
        if total > 0 and day <= today
    )
    longest = 0
    run = 0
    previous = None
    for day in days:
        if previous is not None and day == previous + timedelta(days=1):
            run += 1
        else:
            run = 1
        longest = max(longest, run)
        previous = day

    current = 0
    if days and days[-1] >= today - timedelta(days=1):
        active_days = set(days)
        cursor = days[-1]
        current = 1
        while cursor - timedelta(days=1) in active_days:
            current += 1
            cursor -= timedelta(days=1)

    return {'current': current, 'longest': longest, 'today': today}


def solved_total(student, course=None) -> int:
    submissions = Submission.objects.filter(
        student=student,
        status__in=Submission.SOLVED_STATUSES,
    )
    if course is not None:
        submissions = submissions.filter(_course_condition(course))
    return submissions.values('assignment_id', 'task_id').distinct().count()


def solved_totals(students) -> dict:
    rows = (
        Submission.objects
        .filter(student__in=students, status__in=Submission.SOLVED_STATUSES)
        .values('student_id', 'assignment_id', 'task_id')
        .distinct()
    )
    counts = {}
    for row in rows:
        counts[row['student_id']] = counts.get(row['student_id'], 0) + 1
    return counts


def assignment_progress(student, assignments=None, course=None) -> list:
    if assignments is None:
        assignments = _visible_assignments(student)
        if course is not None:
            assignments = assignments.filter(
                Q(class_group__course=course)
                | Q(lesson__module__course=course)
            )
    assignments = list(assignments.prefetch_related('tasks'))
    solved_rows = (
        Submission.objects
        .filter(
            assignment__in=assignments,
            student=student,
            status__in=Submission.SOLVED_STATUSES,
        )
        .values('assignment_id')
        .annotate(solved=Count('task_id', distinct=True))
    )
    solved_map = {row['assignment_id']: row['solved'] for row in solved_rows}
    result = []
    for assignment in assignments:
        solved = solved_map.get(assignment.pk, 0)
        total = assignment.tasks.count()
        result.append({
            'assignment': assignment,
            'solved': solved,
            'total': total,
            'percent': round(solved / total * 100) if total else 0,
        })
    return result


def class_progress(class_group) -> dict:
    students = list(class_group.students.all())
    assignments = list(class_group.assignments.prefetch_related('tasks'))
    totals = {
        assignment.pk: assignment.tasks.count()
        for assignment in assignments
    }
    solved_rows = (
        Submission.objects
        .filter(
            assignment__in=assignments,
            student__in=students,
            status__in=Submission.SOLVED_STATUSES,
        )
        .values('student_id', 'assignment_id')
        .annotate(solved=Count('task_id', distinct=True))
    )
    solved_map = {
        (row['student_id'], row['assignment_id']): row['solved']
        for row in solved_rows
    }
    total = sum(totals.values())
    rows = []
    for student in students:
        solved = sum(
            solved_map.get((student.pk, assignment.pk), 0)
            for assignment in assignments
        )
        rows.append({
            'student': student,
            'solved': solved,
            'total': total,
            'percent': round(solved / total * 100) if total else 0,
        })
    class_percent = (
        round(sum(row['percent'] for row in rows) / len(rows))
        if rows else 0
    )
    return {'rows': rows, 'class_percent': class_percent}


def student_stats(student, course=None) -> dict:
    counts = solved_counts_by_day(student, course=course)
    streaks = activity_streaks(counts)
    return {
        'solved_total': solved_total(student, course=course),
        'assignment_progress': assignment_progress(student, course=course),
        'heatmap': counts,
        'current_streak': streaks['current'],
        'longest_streak': streaks['longest'],
    }


def _courses_condition(courses):
    return (
        Q(lesson__module__course__in=courses)
        | Q(assignment__class_group__course__in=courses)
        | Q(assignment__lesson__module__course__in=courses)
    )


def course_students(courses=None):
    students = get_user_model().objects.filter(role='student')
    if courses is None:
        member_ids = set(
            ClassGroup.objects
            .filter(course__isnull=False)
            .values_list('students__pk', flat=True)
        )
        submission_ids = set(
            Submission.objects
            .filter(
                Q(lesson__module__course__isnull=False)
                | Q(assignment__class_group__course__isnull=False)
                | Q(assignment__lesson__module__course__isnull=False)
            )
            .values_list('student_id', flat=True)
        )
        ids = (member_ids | submission_ids) - {None}
        return students.filter(pk__in=ids)
    course_ids = [course.pk for course in courses]
    member_ids = set(
        ClassGroup.objects
        .filter(course_id__in=course_ids)
        .values_list('students__pk', flat=True)
    )
    submission_ids = set(
        Submission.objects
        .filter(_courses_condition(course_ids))
        .values_list('student_id', flat=True)
    )
    ids = (member_ids | submission_ids) - {None}
    return students.filter(pk__in=ids)


def site_summary() -> dict:
    total = Submission.objects.count()
    correct = Submission.objects.filter(
        status__in=Submission.SOLVED_STATUSES,
    ).count()
    return {
        'students': get_user_model().objects.filter(role='student').count(),
        'courses': Course.objects.count(),
        'modules': CourseModule.objects.count(),
        'tasks': Task.objects.count(),
        'submissions': total,
        'correct': correct,
        'correct_percent': round(correct / total * 100) if total else 0,
    }


def student_rating(courses=None, period=DEFAULT_RATING_PERIOD) -> dict:
    period_info = RATING_PERIOD_MAP.get(
        period, RATING_PERIOD_MAP[DEFAULT_RATING_PERIOD],
    )
    start = timezone.now() - timedelta(days=period_info['days'])
    students = list(
        course_students(courses)
        .order_by('last_name', 'first_name', 'username', 'pk')
    )
    solved_map = {}
    course_titles = {}
    if students:
        submissions = Submission.objects.filter(
            student__in=students,
            status__in=Submission.SOLVED_STATUSES,
            created_at__gte=start,
        )
        if courses is not None:
            submissions = submissions.filter(_courses_condition(courses))
        solved_map = {
            row['student_id']: row['solved']
            for row in (
                submissions
                .values('student_id')
                .annotate(solved=Count('task_id', distinct=True))
            )
        }

        course_rows = ClassGroup.objects.filter(
            course__isnull=False, students__in=students,
        )
        if courses is not None:
            course_rows = course_rows.filter(course__in=courses)
        memberships = (
            course_rows
            .values_list('students__pk', 'course__title', 'course_id')
            .distinct()
        )
        for student_id, title, _course_id in memberships:
            titles = course_titles.setdefault(student_id, [])
            if title not in titles:
                titles.append(title)

    rows = [
        {
            'student': student,
            'solved': solved_map.get(student.pk, 0),
            'courses': course_titles.get(student.pk, []),
        }
        for student in students
    ]
    rows.sort(key=lambda row: (
        -row['solved'],
        (row['student'].last_name or '').lower(),
        (row['student'].first_name or '').lower(),
        (row['student'].username or '').lower(),
    ))
    place = 0
    previous = None
    for index, row in enumerate(rows, start=1):
        if row['solved'] != previous:
            place = index
            previous = row['solved']
        row['place'] = place

    return {
        'period': period_info,
        'rows': rows,
        'students_count': len(rows),
        'total_solved': sum(row['solved'] for row in rows),
        'top_solved': rows[0]['solved'] if rows else 0,
    }


def _percent(correct: int, total: int) -> int:
    return round(correct / total * 100) if total else 0


def _module_condition(module):
    return Q(lesson__module=module) | Q(assignment__lesson__module=module)


def _module_answer_totals(module_ids) -> dict:
    if not module_ids:
        return {}
    rows = (
        Submission.objects
        .filter(
            Q(lesson__module_id__in=module_ids)
            | Q(assignment__lesson__module_id__in=module_ids)
        )
        .annotate(
            module_id=Coalesce(
                'lesson__module_id', 'assignment__lesson__module_id',
            ),
        )
        .values('module_id')
        .annotate(
            total=Count('pk'),
            correct=Count(
                'pk', filter=Q(status__in=Submission.SOLVED_STATUSES),
            ),
        )
    )
    return {
        row['module_id']: {'total': row['total'], 'correct': row['correct']}
        for row in rows
    }


def modules_answer_stats(modules) -> list:
    modules = list(modules)
    totals = _module_answer_totals([module.pk for module in modules])
    result = []
    for module in modules:
        row = totals.get(module.pk, {'total': 0, 'correct': 0})
        result.append({
            'module': module,
            'type_label': 'Пробник' if module.course.flat_modules else 'Модуль',
            'total': row['total'],
            'correct': row['correct'],
            'percent': _percent(row['correct'], row['total']),
        })
    return result


def _task_display_number(task, index: int) -> int:
    raw = (task.task_number or '').split('_', 1)[0].strip()
    return int(raw) if raw.isdigit() else index


def _module_task_numbers(module) -> dict:
    entries = list(
        LessonTask.objects
        .filter(lesson__module=module)
        .select_related('task')
        .order_by('lesson__order', 'lesson_id', 'order', 'id')
    )
    numbers = {}
    by_lesson = {}
    for entry in entries:
        by_lesson.setdefault(entry.lesson_id, []).append(entry)
    for lesson_entries in by_lesson.values():
        candidates = [
            _task_display_number(entry.task, index)
            for index, entry in enumerate(lesson_entries, start=1)
        ]
        if len(lesson_entries) >= 10 and len(set(candidates)) == 1:
            candidates = list(range(1, len(lesson_entries) + 1))
        for entry, number in zip(lesson_entries, candidates):
            numbers.setdefault(entry.task_id, number)
    return numbers


def module_task_chart(module) -> dict:
    task_numbers = _module_task_numbers(module)
    labels = sorted(set(task_numbers.values()))
    if not labels:
        return {'labels': [], 'percent': [], 'correct': [], 'total': []}

    totals = {}
    corrects = {}
    rows = (
        Submission.objects
        .filter(_module_condition(module))
        .values('task_id')
        .annotate(
            total=Count('pk'),
            correct=Count(
                'pk', filter=Q(status__in=Submission.SOLVED_STATUSES),
            ),
        )
    )
    for row in rows:
        number = task_numbers.get(row['task_id'])
        if number is None:
            continue
        totals[number] = totals.get(number, 0) + row['total']
        corrects[number] = corrects.get(number, 0) + row['correct']

    return {
        'labels': labels,
        'percent': [
            _percent(corrects.get(number, 0), totals.get(number, 0))
            for number in labels
        ],
        'correct': [corrects.get(number, 0) for number in labels],
        'total': [totals.get(number, 0) for number in labels],
    }


def module_answer_stats_detail(module) -> dict:
    rows = (
        Submission.objects
        .filter(_module_condition(module))
        .values(
            'student_id',
            'student__first_name',
            'student__last_name',
            'student__username',
        )
        .annotate(
            total=Count('pk'),
            correct=Count(
                'pk', filter=Q(status__in=Submission.SOLVED_STATUSES),
            ),
        )
    )
    students = []
    total = 0
    correct = 0
    for row in rows:
        total += row['total']
        correct += row['correct']
        name = (
            f"{row['student__first_name']} {row['student__last_name']}".strip()
            or row['student__username']
        )
        students.append({
            'name': name,
            'username': row['student__username'],
            'total': row['total'],
            'correct': row['correct'],
            'percent': _percent(row['correct'], row['total']),
        })
    students.sort(key=lambda item: (
        -item['percent'],
        -item['correct'],
        -item['total'],
        item['name'].lower(),
    ))
    return {
        'module': module,
        'type_label': 'Пробник' if module.course.flat_modules else 'Модуль',
        'rows': students,
        'students_count': len(students),
        'total': total,
        'correct': correct,
        'percent': _percent(correct, total),
        'task_chart': module_task_chart(module),
    }
