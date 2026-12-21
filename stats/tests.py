from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import ParentLink
from assignments.models import Assignment, ClassGroup, Submission
from tasks.models import (
    Course,
    CourseModule,
    Lesson,
    LessonTask,
    Task,
    TaskBank,
    Topic,
)

from .heatmap import build_heatmap, level_for
from .services import (
    activity_streaks,
    module_task_chart,
    solved_counts_by_day,
    task_results_chart,
)
from .templatetags.stats_tags import plural_ru


def create_user(username, role):
    return get_user_model().objects.create_user(
        username=username, password='pass12345', role=role,
    )


class StatsViewsBase(TestCase):
    def setUp(self):
        self.teacher = create_user('teacher', 'teacher')
        self.other_teacher = create_user('other_teacher', 'teacher')
        self.student = create_user('student', 'student')
        self.other_student = create_user('other_student', 'student')
        self.parent = create_user('parent', 'parent')
        self.task = Task.objects.create(title='Задача', author=self.teacher)
        self.assignment = Assignment.objects.create(
            title='ДЗ', author=self.teacher,
        )
        self.assignment.students.set([self.student])
        self.assignment.tasks.set([self.task])

    def make_submission(self, student, status, created_at):
        submission = Submission.objects.create(
            assignment=self.assignment, task=self.task,
            student=student, status=status,
        )
        Submission.objects.filter(pk=submission.pk).update(created_at=created_at)
        return submission


class MyStatsTests(StatsViewsBase):
    def test_student_sees_own_stats(self):
        self.make_submission(
            self.student, Submission.Status.OK, timezone.now() - timedelta(days=1),
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse('my_stats'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Активность за последний год')
        self.assertContains(response, 'задача решена')

    def test_parent_redirected_from_my_stats(self):
        self.client.force_login(self.parent)
        response = self.client.get(reverse('my_stats'))
        self.assertRedirects(response, reverse('home'))

    def test_anonymous_redirected(self):
        response = self.client.get(reverse('my_stats'))
        self.assertRedirects(response, f'{reverse("account_login")}?next={reverse("my_stats")}')


class StudentStatsTests(StatsViewsBase):
    def test_student_sees_own_page(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertEqual(response.status_code, 200)

    def test_student_cannot_see_other_student(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('student_stats', args=[self.other_student.pk]))
        self.assertEqual(response.status_code, 404)

    def test_parent_sees_child(self):
        ParentLink.objects.create(parent=self.parent, child=self.student)
        self.client.force_login(self.parent)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertEqual(response.status_code, 200)

    def test_parent_cannot_see_unrelated_child(self):
        self.client.force_login(self.parent)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertEqual(response.status_code, 404)

    def test_teacher_sees_student(self):
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertEqual(response.status_code, 200)

    def test_other_teacher_cannot_see_student(self):
        self.client.force_login(self.other_teacher)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertEqual(response.status_code, 404)

    def test_teacher_sees_student_from_own_class(self):
        class_group = ClassGroup.objects.create(
            title='9А', teacher=self.teacher,
        )
        class_group.students.add(self.other_student)
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('student_stats', args=[self.other_student.pk]),
        )
        self.assertEqual(response.status_code, 200)

    def test_solved_counts_shown(self):
        self.make_submission(
            self.student, Submission.Status.OK, timezone.now() - timedelta(days=1),
        )
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '1</div>')
        self.assertContains(response, 'Прогресс по заданиям')

    def test_activity_summary_shown(self):
        self.make_submission(
            self.student, Submission.Status.OK, timezone.now(),
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertContains(response, 'Активность за последний год')
        self.assertContains(response, 'Следующий день в 00:00 МСК')
        self.assertContains(response, 'heatmap-tooltip')
        self.assertContains(response, 'data-date=')
        self.assertContains(response, 'день без перерыва')
        self.assertContains(response, 'задача решена')

    def test_progress_percent(self):
        self.make_submission(
            self.student, Submission.Status.OK, timezone.now(),
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse('student_stats', args=[self.student.pk]))
        self.assertContains(response, '100%')


class CourseFilterTests(StatsViewsBase):
    def setUp(self):
        super().setUp()
        self.course_a = Course.objects.create(
            title='infa ЕГЭ', author=self.teacher,
        )
        self.course_b = Course.objects.create(
            title='probniki ЕГЭ', author=self.teacher,
        )
        module = CourseModule.objects.create(
            course=self.course_a, title='Модуль', order=1,
        )
        self.lesson = Lesson.objects.create(
            module=module, title='Урок', author=self.teacher,
        )
        for title, course in (('9А', self.course_a), ('9Б', self.course_b)):
            class_group = ClassGroup.objects.create(
                title=title, teacher=self.teacher, course=course,
            )
            class_group.students.add(self.student)
        Submission.objects.create(
            lesson=self.lesson, task=self.task, student=self.student,
            status=Submission.Status.OK,
        )

    def test_course_selector_lists_student_courses(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('my_stats'))
        self.assertEqual(
            list(response.context['courses']),
            [self.course_a, self.course_b],
        )
        self.assertEqual(response.context['selected_course'], None)
        self.assertContains(response, 'infa ЕГЭ')
        self.assertContains(response, 'probniki ЕГЭ')

    def test_heatmap_counts_only_selected_course(self):
        self.client.force_login(self.student)
        response = self.client.get(
            f'{reverse("my_stats")}?course={self.course_a.pk}',
        )
        self.assertEqual(response.context['selected_course'], self.course_a)
        self.assertEqual(sum(response.context['stats']['heatmap'].values()), 1)
        self.assertEqual(response.context['stats']['solved_total'], 1)

        response = self.client.get(
            f'{reverse("my_stats")}?course={self.course_b.pk}',
        )
        self.assertEqual(response.context['selected_course'], self.course_b)
        self.assertEqual(sum(response.context['stats']['heatmap'].values()), 0)
        self.assertEqual(response.context['stats']['current_streak'], 0)
        self.assertEqual(response.context['stats']['solved_total'], 0)

    def test_unknown_course_falls_back_to_all(self):
        self.client.force_login(self.student)
        response = self.client.get(f'{reverse("my_stats")}?course=999')
        self.assertEqual(response.context['selected_course'], None)
        self.assertEqual(sum(response.context['stats']['heatmap'].values()), 1)

    def test_chart_course_defaults_to_page_course(self):
        self.client.force_login(self.student)
        response = self.client.get(
            f'{reverse("my_stats")}?course={self.course_a.pk}',
        )
        self.assertEqual(response.context['chart_course'], self.course_a)

    def test_chart_course_selected_independently(self):
        self.client.force_login(self.student)
        response = self.client.get(
            f'{reverse("my_stats")}?chart_course={self.course_b.pk}',
        )
        self.assertEqual(response.context['selected_course'], None)
        self.assertEqual(response.context['chart_course'], self.course_b)

    def test_solved_counts_filter_by_course(self):
        self.assertEqual(
            sum(solved_counts_by_day(
                self.student, course=self.course_a,
            ).values()),
            1,
        )
        self.assertEqual(
            sum(solved_counts_by_day(
                self.student, course=self.course_b,
            ).values()),
            0,
        )

    def test_assignment_progress_filtered_by_course(self):
        class_a = ClassGroup.objects.get(title='9А')
        class_b = ClassGroup.objects.get(title='9Б')
        assignment_a = Assignment.objects.create(
            title='ДЗ курса A', author=self.teacher, class_group=class_a,
        )
        assignment_b = Assignment.objects.create(
            title='ДЗ курса B', author=self.teacher, class_group=class_b,
        )
        self.client.force_login(self.student)

        response = self.client.get(
            f'{reverse("my_stats")}?course={self.course_a.pk}',
        )
        titles = [
            item['assignment'].title
            for item in response.context['stats']['assignment_progress']
        ]
        self.assertEqual(titles, [assignment_a.title])

        response = self.client.get(
            f'{reverse("my_stats")}?course={self.course_b.pk}',
        )
        titles = [
            item['assignment'].title
            for item in response.context['stats']['assignment_progress']
        ]
        self.assertEqual(titles, [assignment_b.title])

        response = self.client.get(reverse('my_stats'))
        titles = {
            item['assignment'].title
            for item in response.context['stats']['assignment_progress']
        }
        self.assertEqual(
            titles, {self.assignment.title, assignment_a.title, assignment_b.title},
        )


class TaskResultsChartTests(StatsViewsBase):
    def setUp(self):
        super().setUp()
        self.course = Course.objects.create(
            title='Курс', author=self.teacher,
        )
        module = CourseModule.objects.create(
            course=self.course, title='Модуль', order=1,
        )
        self.lesson = Lesson.objects.create(
            module=module, title='Урок', author=self.teacher,
        )
        bank = TaskBank.objects.create(name='Банк', author=self.teacher)
        self.topic_a = Topic.objects.create(
            bank=bank, name='Тема A', order=1,
        )
        self.topic_b = Topic.objects.create(
            bank=bank, name='Тема B', order=2,
        )
        self.task_a1 = Task.objects.create(
            title='A1', author=self.teacher, bank=bank,
            topic=self.topic_a, task_number='1',
        )
        self.task_a2 = Task.objects.create(
            title='A2', author=self.teacher, bank=bank,
            topic=self.topic_a, task_number='2',
        )
        self.task_b1 = Task.objects.create(
            title='B1', author=self.teacher, bank=bank,
            topic=self.topic_b, task_number='3',
        )
        for order, task in enumerate(
            (self.task_a1, self.task_a2, self.task_b1), start=1,
        ):
            LessonTask.objects.create(
                lesson=self.lesson, task=task, order=order,
            )
        class_group = ClassGroup.objects.create(
            title='9А', teacher=self.teacher, course=self.course,
        )
        class_group.students.add(self.student)
        for status in (Submission.Status.INCORRECT, Submission.Status.OK):
            Submission.objects.create(
                lesson=self.lesson, task=self.task_a1,
                student=self.student, status=status,
            )
        Submission.objects.create(
            lesson=self.lesson, task=self.task_b1,
            student=self.student, status=Submission.Status.WA,
        )

    def test_chart_labels_cover_topics_one_to_27(self):
        chart = task_results_chart(self.student, course=self.course)
        self.assertEqual(chart['labels'], list(range(1, 28)))
        self.assertEqual(len(chart['attempts']), len(chart['labels']))
        self.assertEqual(len(chart['solved']), len(chart['labels']))

    def test_counts_attempts_and_solved_by_topic(self):
        chart = task_results_chart(self.student, course=self.course)
        self.assertEqual(chart['attempts'][0], 2)
        self.assertEqual(chart['solved'][0], 1)
        self.assertEqual(chart['attempts'][1], 1)
        self.assertEqual(chart['solved'][1], 0)

    def test_average_layers(self):
        chart = task_results_chart(self.student, course=self.course)
        self.assertEqual(chart['attempts_avg'][0], 2.0)
        self.assertEqual(chart['solved_avg'][0], 1.0)
        self.assertEqual(chart['attempts_avg'][1], 1.0)
        self.assertEqual(chart['solved_avg'][1], 0)

    def test_page_renders_chart(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('my_stats'))
        self.assertEqual(response.context['task_chart']['labels'][0], 1)
        self.assertContains(response, 'Решённые задания по темам')
        self.assertContains(response, 'task-chart-data')
        self.assertContains(response, 'Средние попытки')
        self.assertContains(response, 'chart-toggle')


class ParentChildrenTests(StatsViewsBase):
    def test_parent_lists_children(self):
        ParentLink.objects.create(parent=self.parent, child=self.student)
        self.client.force_login(self.parent)
        response = self.client.get(reverse('parent_children'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'student')

    def test_student_redirected_from_children(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('parent_children'))
        self.assertRedirects(response, reverse('home'))


class ClassStatsTests(StatsViewsBase):
    def setUp(self):
        super().setUp()
        self.class_group = ClassGroup.objects.create(title='9Б', teacher=self.teacher)
        self.class_group.students.set([self.student, self.other_student])
        self.assignment.class_group = self.class_group
        self.assignment.save()

    def test_teacher_sees_class_stats(self):
        self.make_submission(
            self.student, Submission.Status.OK, timezone.now(),
        )
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('class_stats', args=[self.class_group.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Средняя успеваемость')

    def test_other_teacher_cannot_see(self):
        self.client.force_login(self.other_teacher)
        response = self.client.get(reverse('class_stats', args=[self.class_group.pk]))
        self.assertEqual(response.status_code, 404)


class SiteStatsTests(TestCase):
    def setUp(self):
        self.teacher = create_user('teacher', 'teacher')
        self.parent = create_user('parent', 'parent')
        self.anna = create_user('anna', 'student')
        self.anna.first_name = 'Анна'
        self.anna.last_name = 'Альфа'
        self.anna.save()
        self.boris = create_user('boris', 'student')
        self.boris.first_name = 'Борис'
        self.boris.last_name = 'Бета'
        self.boris.save()
        self.vika = create_user('vika', 'student')
        self.vika.first_name = 'Вика'
        self.vika.last_name = 'Вега'
        self.vika.save()

        self.course_a = Course.objects.create(
            title='Информатика', author=self.teacher,
        )
        self.course_b = Course.objects.create(
            title='Пробники ЕГЭ', author=self.teacher, flat_modules=True,
        )
        self.module_a = CourseModule.objects.create(
            course=self.course_a, title='Модуль 1', order=1,
        )
        self.lesson_a = Lesson.objects.create(
            module=self.module_a, title='Урок 1', author=self.teacher,
        )
        self.module_b = CourseModule.objects.create(
            course=self.course_b, title='Пробник 1', order=1,
        )
        self.lesson_b = Lesson.objects.create(
            module=self.module_b, title='Пробник 1', author=self.teacher,
        )
        self.class_a = ClassGroup.objects.create(
            title='10А', teacher=self.teacher, course=self.course_a,
        )
        self.class_a.students.add(self.anna)
        self.class_b = ClassGroup.objects.create(
            title='10Б', teacher=self.teacher, course=self.course_b,
        )
        self.class_b.students.add(self.boris, self.vika)

        self.task1 = Task.objects.create(title='T1', author=self.teacher)
        self.task2 = Task.objects.create(title='T2', author=self.teacher)
        self.task3 = Task.objects.create(title='T3', author=self.teacher)
        LessonTask.objects.create(lesson=self.lesson_a, task=self.task1, order=1)
        LessonTask.objects.create(lesson=self.lesson_a, task=self.task2, order=2)
        LessonTask.objects.create(lesson=self.lesson_b, task=self.task3, order=1)

    def add_submission(
        self, student, task, status, lesson=None, assignment=None, age=None,
    ):
        submission = Submission.objects.create(
            student=student, task=task, status=status,
            lesson=lesson, assignment=assignment,
        )
        if age is not None:
            Submission.objects.filter(pk=submission.pk).update(
                created_at=timezone.now() - age,
            )
        return submission

    def fill_activity(self):
        self.add_submission(
            self.anna, self.task1, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(hours=2),
        )
        self.add_submission(
            self.anna, self.task1, Submission.Status.INCORRECT,
            lesson=self.lesson_a, age=timedelta(hours=1),
        )
        self.add_submission(
            self.anna, self.task2, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(days=3),
        )
        self.add_submission(
            self.boris, self.task3, Submission.Status.OK,
            lesson=self.lesson_b, age=timedelta(days=10),
        )

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse('site_stats'))
        self.assertRedirects(
            response,
            f'{reverse("account_login")}?next={reverse("site_stats")}',
        )

    def test_student_and_parent_redirected_home(self):
        for user in (self.anna, self.parent):
            self.client.force_login(user)
            response = self.client.get(reverse('site_stats'))
            self.assertRedirects(response, reverse('home'))

    def test_teacher_home_has_statistics_button(self):
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('home'))
        self.assertContains(response, reverse('site_stats'))
        self.assertContains(response, 'К статистике')
        self.client.force_login(self.anna)
        response = self.client.get(reverse('home'))
        self.assertNotContains(response, reverse('site_stats'))

    def test_summary_counts(self):
        self.fill_activity()
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('site_stats'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Статистика сайта')
        summary = response.context['summary']
        self.assertEqual(summary['students'], 3)
        self.assertEqual(summary['courses'], 2)
        self.assertEqual(summary['modules'], 2)
        self.assertEqual(summary['tasks'], 3)
        self.assertEqual(summary['submissions'], 4)
        self.assertEqual(summary['correct'], 3)
        self.assertEqual(summary['correct_percent'], 75)
        self.assertContains(response, '75%')

    def test_rating_all_courses_periods_and_places(self):
        self.fill_activity()
        self.client.force_login(self.teacher)

        response = self.client.get(reverse('site_stats'))
        rating = response.context['rating']
        self.assertEqual(response.context['period'], 'week')
        self.assertTrue(response.context['is_all_courses'])
        rows = rating['rows']
        self.assertEqual(
            [(row['student'].pk, row['solved']) for row in rows],
            [(self.anna.pk, 2), (self.boris.pk, 0), (self.vika.pk, 0)],
        )
        self.assertEqual([row['place'] for row in rows], [1, 2, 2])
        self.assertEqual(rows[0]['courses'], ['Информатика'])
        self.assertContains(response, 'Анна Альфа')
        self.assertContains(response, 'Борис Бета')

        response = self.client.get(f'{reverse("site_stats")}?period=day')
        rows = response.context['rating']['rows']
        self.assertEqual(
            [(row['student'].pk, row['solved']) for row in rows],
            [(self.anna.pk, 1), (self.boris.pk, 0), (self.vika.pk, 0)],
        )

        response = self.client.get(f'{reverse("site_stats")}?period=two_weeks')
        rows = response.context['rating']['rows']
        self.assertEqual(
            [(row['student'].pk, row['solved'], row['place']) for row in rows],
            [(self.anna.pk, 2, 1), (self.boris.pk, 1, 2), (self.vika.pk, 0, 3)],
        )

        response = self.client.get(f'{reverse("site_stats")}?period=month')
        rows = response.context['rating']['rows']
        self.assertEqual(rows[1]['solved'], 1)

        response = self.client.get(f'{reverse("site_stats")}?period=unknown')
        self.assertEqual(response.context['period'], 'week')
        self.assertEqual(response.context['rating']['rows'][0]['solved'], 2)

    def test_rating_course_filter(self):
        self.fill_activity()
        self.client.force_login(self.teacher)

        response = self.client.get(
            f'{reverse("site_stats")}?courses={self.course_b.pk}',
        )
        self.assertFalse(response.context['is_all_courses'])
        self.assertEqual(
            response.context['selected_course_ids'], {self.course_b.pk},
        )
        self.assertEqual(response.context['course_button_label'], 'Пробники ЕГЭ')
        self.assertEqual(
            [row['student'].pk for row in response.context['rating']['rows']],
            [self.boris.pk, self.vika.pk],
        )
        self.assertEqual(
            response.context['rating']['rows'][0]['solved'], 0,
        )

        response = self.client.get(
            f'{reverse("site_stats")}?courses={self.course_a.pk}'
            f'&courses={self.course_b.pk}',
        )
        self.assertTrue(response.context['is_all_courses'])
        self.assertEqual(response.context['rating']['students_count'], 3)

        response = self.client.get(f'{reverse("site_stats")}?courses=999999')
        self.assertTrue(response.context['is_all_courses'])

    def test_course_filter_limits_submissions(self):
        self.add_submission(
            self.anna, self.task1, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(hours=1),
        )
        assignment = Assignment.objects.create(
            title='Личное ДЗ', author=self.teacher,
        )
        assignment.students.add(self.anna)
        self.add_submission(
            self.anna, self.task2, Submission.Status.OK,
            assignment=assignment, age=timedelta(hours=1),
        )
        self.client.force_login(self.teacher)

        response = self.client.get(reverse('site_stats'))
        self.assertEqual(response.context['rating']['rows'][0]['solved'], 2)
        response = self.client.get(
            f'{reverse("site_stats")}?courses={self.course_a.pk}',
        )
        self.assertEqual(response.context['rating']['rows'][0]['solved'], 1)

    def test_rating_includes_students_by_submissions_and_ignores_others(self):
        outsider = create_user('outsider', 'student')
        self.add_submission(
            outsider, self.task1, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(hours=1),
        )
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('site_stats'))
        ids = [row['student'].pk for row in response.context['rating']['rows']]
        self.assertEqual(ids[0], outsider.pk)
        response = self.client.get(
            f'{reverse("site_stats")}?courses={self.course_b.pk}',
        )
        ids = [row['student'].pk for row in response.context['rating']['rows']]
        self.assertNotIn(outsider.pk, ids)

    def test_module_list_percentages(self):
        self.fill_activity()
        assignment = Assignment.objects.create(
            title='ДЗ по уроку', author=self.teacher,
            lesson=self.lesson_a, class_group=self.class_a,
        )
        self.add_submission(
            self.boris, self.task1, Submission.Status.OK,
            assignment=assignment, age=timedelta(hours=1),
        )
        self.add_submission(
            self.boris, self.task3, Submission.Status.INCORRECT,
            lesson=self.lesson_b, age=timedelta(hours=1),
        )
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('site_stats'))
        modules = response.context['module_list']
        self.assertEqual([item['module'].pk for item in modules], [self.module_a.pk, self.module_b.pk])
        self.assertEqual(
            (modules[0]['type_label'], modules[0]['total'], modules[0]['correct'], modules[0]['percent']),
            ('Модуль', 4, 3, 75),
        )
        self.assertEqual(
            (modules[1]['type_label'], modules[1]['total'], modules[1]['correct'], modules[1]['percent']),
            ('Пробник', 2, 1, 50),
        )
        self.assertContains(response, '75%')
        summary = response.context['summary']
        self.assertEqual((summary['submissions'], summary['correct']), (6, 4))

    def test_module_detail_per_students(self):
        self.fill_activity()
        assignment = Assignment.objects.create(
            title='ДЗ по уроку', author=self.teacher, lesson=self.lesson_a,
        )
        self.add_submission(
            self.boris, self.task1, Submission.Status.OK,
            assignment=assignment, age=timedelta(hours=1),
        )
        self.add_submission(
            self.boris, self.task3, Submission.Status.INCORRECT,
            lesson=self.lesson_b, age=timedelta(hours=1),
        )
        self.client.force_login(self.teacher)

        response = self.client.get(
            f'{reverse("site_stats")}?module={self.module_a.pk}',
        )
        stats = response.context['module_stats']
        self.assertEqual((stats['total'], stats['correct'], stats['percent']), (4, 3, 75))
        self.assertEqual(stats['students_count'], 2)
        self.assertEqual(
            [(row['name'], row['total'], row['correct'], row['percent']) for row in stats['rows']],
            [('Борис Бета', 1, 1, 100), ('Анна Альфа', 3, 2, 67)],
        )
        self.assertContains(response, '75%')
        self.assertContains(response, 'Борис Бета')

        response = self.client.get(
            f'{reverse("site_stats")}?module={self.module_b.pk}',
        )
        stats = response.context['module_stats']
        self.assertEqual((stats['total'], stats['correct'], stats['percent']), (2, 1, 50))
        self.assertEqual(stats['type_label'], 'Пробник')

    def test_module_chart_percent_by_task_number(self):
        self.task1.task_number = '14_1'
        self.task1.save(update_fields=['task_number'])
        self.task2.task_number = '15_1'
        self.task2.save(update_fields=['task_number'])
        task4 = Task.objects.create(title='T4', author=self.teacher)
        LessonTask.objects.create(
            lesson=self.lesson_a, task=task4, order=3,
        )
        task4.task_number = '16_1'
        task4.save(update_fields=['task_number'])
        self.add_submission(
            self.anna, self.task1, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(hours=2),
        )
        self.add_submission(
            self.anna, self.task1, Submission.Status.INCORRECT,
            lesson=self.lesson_a, age=timedelta(hours=1),
        )
        self.add_submission(
            self.boris, self.task2, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(hours=1),
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            f'{reverse("site_stats")}?module={self.module_a.pk}',
        )
        chart = response.context['module_stats']['task_chart']
        self.assertEqual(chart['labels'], [14, 15, 16])
        self.assertEqual(chart['percent'], [50, 100, 0])
        self.assertEqual(chart['correct'], [1, 1, 0])
        self.assertEqual(chart['total'], [2, 1, 0])
        self.assertContains(response, 'module-task-chart')
        self.assertContains(response, 'Статистика выполнения заданий')
        self.assertContains(response, 'module-task-chart-data')

    def test_module_chart_aggregates_tasks_with_same_number(self):
        self.task1.task_number = '14_1'
        self.task1.save(update_fields=['task_number'])
        self.task2.task_number = '14_2'
        self.task2.save(update_fields=['task_number'])
        self.add_submission(
            self.anna, self.task1, Submission.Status.OK,
            lesson=self.lesson_a, age=timedelta(hours=2),
        )
        self.add_submission(
            self.boris, self.task2, Submission.Status.INCORRECT,
            lesson=self.lesson_a, age=timedelta(hours=1),
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            f'{reverse("site_stats")}?module={self.module_a.pk}',
        )
        chart = response.context['module_stats']['task_chart']
        self.assertEqual(chart['labels'], [14])
        self.assertEqual(chart['percent'], [50])
        self.assertEqual(chart['correct'], [1])
        self.assertEqual(chart['total'], [2])

    def test_module_chart_falls_back_to_lesson_order_for_variant_tasks(self):
        module = CourseModule.objects.create(
            course=self.course_a, title='Вариант 1', order=2,
        )
        lesson = Lesson.objects.create(
            module=module, title='Вариант 1', author=self.teacher,
        )
        for number in range(1, 11):
            task = Task.objects.create(
                title=f'V{number}', author=self.teacher,
                task_number=f'1_{number}',
            )
            LessonTask.objects.create(
                lesson=lesson, task=task, order=number,
            )
        chart = module_task_chart(module)
        self.assertEqual(chart['labels'], list(range(1, 11)))
        self.assertEqual(chart['percent'], [0] * 10)
        self.assertEqual(chart['total'], [0] * 10)

    def test_module_filters_are_preserved_and_invalid_falls_back(self):
        self.fill_activity()
        self.client.force_login(self.teacher)
        response = self.client.get(
            f'{reverse("site_stats")}?module={self.module_a.pk}'
            f'&period=day&courses={self.course_b.pk}',
        )
        self.assertEqual(response.context['selected_module_id'], self.module_a.pk)
        self.assertEqual(response.context['period'], 'day')
        self.assertFalse(response.context['is_all_courses'])
        self.assertEqual(
            [row['student'].pk for row in response.context['rating']['rows']],
            [self.boris.pk, self.vika.pk],
        )
        self.assertContains(response, f'name="courses" value="{self.course_b.pk}"')

        response = self.client.get(f'{reverse("site_stats")}?module=999999')
        self.assertIsNone(response.context['module_stats'])
        self.assertIsNone(response.context['selected_module_id'])


class SiteStatsEmptyTests(TestCase):
    def test_page_without_courses(self):
        teacher = create_user('teacher', 'teacher')
        self.client.force_login(teacher)
        response = self.client.get(reverse('site_stats'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['rating']['rows'], [])
        self.assertEqual(response.context['module_list'], [])
        self.assertContains(response, 'В выбранных курсах пока нет учеников.')
        self.assertContains(response, 'На сайте пока нет пробников и модулей.')


class StreakTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()

    def test_empty_counts(self):
        result = activity_streaks({})
        self.assertEqual(result['current'], 0)
        self.assertEqual(result['longest'], 0)

    def test_consecutive_days(self):
        counts = {
            self.today: 2,
            self.today - timedelta(days=1): 1,
            self.today - timedelta(days=2): 3,
        }
        result = activity_streaks(counts)
        self.assertEqual(result['current'], 3)
        self.assertEqual(result['longest'], 3)

    def test_gap_splits_streaks(self):
        counts = {
            self.today: 1,
            self.today - timedelta(days=1): 1,
            self.today - timedelta(days=3): 1,
            self.today - timedelta(days=4): 1,
            self.today - timedelta(days=5): 1,
        }
        result = activity_streaks(counts)
        self.assertEqual(result['current'], 2)
        self.assertEqual(result['longest'], 3)

    def test_current_streak_survives_until_yesterday(self):
        counts = {
            self.today - timedelta(days=1): 1,
            self.today - timedelta(days=2): 1,
        }
        result = activity_streaks(counts)
        self.assertEqual(result['current'], 2)

    def test_stale_activity_resets_current_streak(self):
        counts = {self.today - timedelta(days=3): 1}
        result = activity_streaks(counts)
        self.assertEqual(result['current'], 0)
        self.assertEqual(result['longest'], 1)

    def test_zero_count_day_does_not_break_streak(self):
        counts = {
            self.today: 1,
            self.today - timedelta(days=1): 0,
            self.today - timedelta(days=2): 1,
        }
        result = activity_streaks(counts)
        self.assertEqual(result['current'], 1)
        self.assertEqual(result['longest'], 1)


class PluralRuTests(TestCase):
    def test_days(self):
        forms = 'день,дня,дней'
        self.assertEqual(plural_ru(1, forms), 'день')
        self.assertEqual(plural_ru(3, forms), 'дня')
        self.assertEqual(plural_ru(5, forms), 'дней')
        self.assertEqual(plural_ru(11, forms), 'дней')
        self.assertEqual(plural_ru(21, forms), 'день')
        self.assertEqual(plural_ru(24, forms), 'дня')

    def test_tasks(self):
        forms = 'задача решена,задачи решено,задач решено'
        self.assertEqual(plural_ru(1, forms), 'задача решена')
        self.assertEqual(plural_ru(2, forms), 'задачи решено')
        self.assertEqual(plural_ru(810, forms), 'задач решено')


class HeatmapTests(TestCase):
    def test_shape(self):
        today = timezone.localdate()
        result = build_heatmap({})
        self.assertEqual(len(result['columns']), 53)
        self.assertEqual(len(result['rows']), 7)
        for week in result['columns']:
            self.assertEqual(len(week), 7)
        last_week = result['columns'][-1]
        if today.weekday() < 6:
            self.assertTrue(last_week[-1]['in_future'])
        else:
            self.assertFalse(last_week[-1]['in_future'])
        today_cells = [c for c in last_week if c['date'] == today]
        self.assertTrue(today_cells)
        self.assertFalse(today_cells[0]['in_future'])
        self.assertEqual(result['today'], today)

    def test_month_labels_skip_partial_first_month(self):
        result = build_heatmap({}, today=date(2026, 11, 17))
        self.assertEqual(result['month_labels'][0]['index'], 2)
        self.assertEqual(result['month_labels'][0]['name'], 'дек.')
        self.assertEqual(result['month_labels'][-1]['name'], 'нояб.')

    def test_date_label(self):
        today = date(2026, 11, 17)
        result = build_heatmap({}, today=today)
        cells = [cell for week in result['columns'] for cell in week]
        cell = next(c for c in cells if c['date'] == today)
        self.assertEqual(cell['date_label'], '17 ноября 2026 г.')

    def test_levels(self):
        today = date.today()
        self.assertEqual(level_for(0), 0)
        self.assertEqual(level_for(1), 1)
        self.assertEqual(level_for(2), 1)
        self.assertEqual(level_for(3), 2)
        self.assertEqual(level_for(4), 2)
        self.assertEqual(level_for(5), 3)
        self.assertEqual(level_for(6), 3)
        self.assertEqual(level_for(9), 4)
        result = build_heatmap({today: 3})
        cells = [cell for week in result['columns'] for cell in week]
        today_cells = [c for c in cells if c['date'] == today]
        self.assertEqual(today_cells[0]['count'], 3)
        self.assertEqual(today_cells[0]['level'], 2)
