from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from accounts.decorators import teacher_required
from assignments.models import ClassGroup
from tasks.models import Course, CourseModule

from . import services
from .heatmap import build_heatmap


def _can_view_student(user, student) -> bool:
    if user == student:
        return True
    if user.is_teacher:
        return (
            student.class_groups.filter(teacher_id=user.pk).exists()
            or student.direct_assignments.filter(author_id=user.pk).exists()
        )
    return user.children.filter(child=student).exists()


def _get_visible_student(user, pk):
    student = get_object_or_404(
        get_user_model().objects.filter(role='student'),
        pk=pk,
    )
    if not _can_view_student(user, student):
        raise Http404
    return student


def _find_course(courses, value):
    if value.isdigit():
        return next(
            (course for course in courses if course.pk == int(value)),
            None,
        )
    return None


def _stats_page_context(request, student):
    courses = list(services.student_courses(student))
    selected_course = _find_course(courses, request.GET.get('course', ''))
    chart_course = selected_course
    if 'chart_course' in request.GET:
        chart_course = _find_course(
            courses, request.GET.get('chart_course', ''),
        )
    stats = services.student_stats(student, course=selected_course)
    return {
        'student': student,
        'stats': stats,
        'heatmap': build_heatmap(stats['heatmap']),
        'task_chart': services.task_results_chart(
            student, course=chart_course,
        ),
        'courses': courses,
        'selected_course': selected_course,
        'chart_course': chart_course,
    }


@login_required
def my_stats(request):
    if not request.user.is_student:
        messages.warning(request, 'Эта страница доступна только ученику.')
        return redirect('home')
    return render(
        request,
        'stats/student_stats.html',
        _stats_page_context(request, request.user),
    )


@login_required
def student_stats(request, pk):
    student = _get_visible_student(request.user, pk)
    return render(
        request,
        'stats/student_stats.html',
        _stats_page_context(request, student),
    )


@login_required
def parent_children(request):
    if not request.user.is_parent:
        messages.warning(request, 'Эта страница доступна только родителю.')
        return redirect('home')
    child_users = [
        link.child for link in request.user.children.select_related('child')
    ]
    solved_map = services.solved_totals(child_users)
    children = [
        {'child': child, 'solved': solved_map.get(child.pk, 0)}
        for child in child_users
    ]
    return render(request, 'stats/parent_children.html', {'children': children})


@teacher_required
def class_stats(request, pk):
    class_group = get_object_or_404(ClassGroup, pk=pk, teacher=request.user)
    progress = services.class_progress(class_group)
    return render(request, 'stats/class_stats.html', {
        'class_group': class_group,
        'rows': progress['rows'],
        'class_percent': progress['class_percent'],
    })


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _stats_url(params) -> str:
    cleaned = {}
    for key, value in params.items():
        if value in (None, '', [], ()):
            continue
        cleaned[key] = value
    query = urlencode(cleaned, doseq=True)
    return f'?{query}' if query else '?'


@teacher_required
def site_stats(request):
    all_courses = list(Course.objects.order_by('created_at', 'pk'))
    all_course_ids = {course.pk for course in all_courses}

    requested_ids = set()
    for raw in request.GET.getlist('courses'):
        value = _parse_int(raw)
        if value in all_course_ids:
            requested_ids.add(value)
    if requested_ids and requested_ids != all_course_ids:
        selected_course_ids = requested_ids
        scope_courses = [
            course for course in all_courses if course.pk in requested_ids
        ]
        is_all_courses = False
    else:
        selected_course_ids = all_course_ids
        scope_courses = all_courses
        is_all_courses = True

    period = request.GET.get('period', '')
    if period not in services.RATING_PERIOD_MAP:
        period = services.DEFAULT_RATING_PERIOD

    all_modules = list(CourseModule.objects.select_related('course'))
    course_rank = {
        course.pk: index for index, course in enumerate(all_courses)
    }
    all_modules.sort(key=lambda module: (
        course_rank.get(module.course_id, len(all_courses)),
        module.order,
        module.pk,
    ))
    grouped_modules = {}
    for module in all_modules:
        grouped_modules.setdefault(module.course_id, []).append(module)
    module_groups = [
        {'course': course, 'modules': grouped_modules[course.pk]}
        for course in all_courses
        if course.pk in grouped_modules
    ]

    selected_module_id = _parse_int(request.GET.get('module'))
    selected_module = next(
        (module for module in all_modules if module.pk == selected_module_id),
        None,
    )
    if selected_module is None:
        selected_module_id = None

    selected_course_params = (
        sorted(selected_course_ids) if not is_all_courses else []
    )
    module_list = services.modules_answer_stats(all_modules)
    for item in module_list:
        item['url'] = _stats_url({
            'period': period,
            'courses': selected_course_params,
            'module': item['module'].pk,
        })

    period_links = [
        {
            'key': key,
            'label': label,
            'active': key == period,
            'url': _stats_url({
                'period': key,
                'courses': selected_course_params,
                'module': selected_module_id,
            }),
        }
        for key, label, _days in services.RATING_PERIODS
    ]
    all_courses_url = _stats_url({
        'period': period,
        'module': selected_module_id,
    })
    if is_all_courses:
        course_button_label = 'Все курсы'
    elif len(scope_courses) == 1:
        course_button_label = scope_courses[0].title
    else:
        course_button_label = f'Курсы: {len(scope_courses)}'

    rating = services.student_rating(
        None if is_all_courses else scope_courses, period,
    )
    module_stats = (
        services.module_answer_stats_detail(selected_module)
        if selected_module is not None else None
    )
    return render(request, 'stats/site_stats.html', {
        'summary': services.site_summary(),
        'rating': rating,
        'period': period,
        'period_links': period_links,
        'all_courses': all_courses,
        'selected_course_ids': selected_course_ids,
        'selected_course_params': selected_course_params,
        'is_all_courses': is_all_courses,
        'scope_courses': scope_courses,
        'course_button_label': course_button_label,
        'all_courses_url': all_courses_url,
        'module_groups': module_groups,
        'module_list': module_list,
        'selected_module_id': selected_module_id,
        'module_stats': module_stats,
    })
