import re
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import connection
from django.test import TestCase as DjangoTestCase
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from tasks.models import (
    AnswerOption,
    Course,
    CourseModule,
    Lesson,
    LessonTask,
    Task,
    TaskBank,
    TaskBlock,
    Topic,
)
from tasks.models import TestCase as TaskTestCase

from .invites import PENDING_CLASS_INVITE_SESSION_KEY
from .models import Assignment, ClassGroup, Submission

User = get_user_model()


@override_settings(SANDBOX_ALLOW_SUBPROCESS=True)
class AssignmentFlowTests(DjangoTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username='teacher', password='pass12345', role=User.Role.TEACHER,
        )
        self.student = User.objects.create_user(
            username='student', password='pass12345', role=User.Role.STUDENT,
        )
        self.other_student = User.objects.create_user(
            username='other', password='pass12345', role=User.Role.STUDENT,
        )
        self.choice_task = Task.objects.create(
            title='Выбор', type=Task.Type.TEXT, author=self.teacher,
            answer_mode=Task.AnswerMode.CHOICE,
        )
        self.option_ok = AnswerOption.objects.create(
            task=self.choice_task, text='8', is_correct=True, order=0,
        )
        AnswerOption.objects.create(task=self.choice_task, text='16', is_correct=False, order=1)
        self.short_task = Task.objects.create(
            title='Краткий', type=Task.Type.TEXT, author=self.teacher,
            answer_mode=Task.AnswerMode.SHORT, correct_answer='42',
        )
        self.prog_task = Task.objects.create(
            title='A+B', type=Task.Type.PROGRAMMING, author=self.teacher,
            time_limit_ms=1000, memory_limit_mb=128,
        )
        TaskTestCase.objects.create(
            task=self.prog_task, input_data='2 3\n', expected_output='5\n', is_public=True,
        )
        self.gap_task = Task.objects.create(
            title='Пропуски', type=Task.Type.GAP, author=self.teacher,
            body='Заполните пропуски.',
        )
        TaskBlock.objects.create(
            task=self.gap_task, kind=TaskBlock.Kind.TEXT, text='2 + 2 = ', order=0,
        )
        TaskBlock.objects.create(
            task=self.gap_task, kind=TaskBlock.Kind.GAP, answers='4\nчетыре', order=1,
        )
        TaskBlock.objects.create(
            task=self.gap_task, kind=TaskBlock.Kind.TEXT, text=', а 3 × 3 = ', order=2,
        )
        TaskBlock.objects.create(
            task=self.gap_task, kind=TaskBlock.Kind.GAP, answers='9', order=3,
        )
        self.class_group = ClassGroup.objects.create(title='9А', teacher=self.teacher)
        self.class_group.students.set([self.student, self.other_student])
        self.assignment = Assignment.objects.create(
            title='ДЗ №1', author=self.teacher, class_group=self.class_group,
        )
        self.assignment.tasks.set([self.choice_task, self.short_task, self.prog_task, self.gap_task])
        self.client.force_login(self.student)

    def test_effective_students_from_class(self):
        self.assertEqual(
            set(self.assignment.effective_students),
            {self.student, self.other_student},
        )

    def test_student_sees_assignment(self):
        response = self.client.get(reverse('my_assignments'))
        self.assertContains(response, 'ДЗ №1')

    def test_other_student_not_in_class(self):
        stranger = User.objects.create_user(username='stranger', password='x', role=User.Role.STUDENT)
        self.client.force_login(stranger)
        response = self.client.get(reverse('my_assignments'))
        self.assertNotContains(response, 'ДЗ №1')

    def test_solve_choice_correct(self):
        response = self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.choice_task.pk]),
            {'answer_option': self.option_ok.pk},
        )
        self.assertEqual(response.status_code, 302)
        sub = Submission.objects.get(task=self.choice_task)
        self.assertEqual(sub.status, Submission.Status.CORRECT)
        self.assertEqual(sub.answer_option, self.option_ok)

    def test_duplicate_submission_token_is_rejected(self):
        url = reverse('solve_task', args=[self.assignment.pk, self.choice_task.pk])
        response = self.client.get(url)
        token = response.context['submission_token']
        payload = {'answer_option': self.option_ok.pk, 'submission_token': token}
        self.client.post(url, payload)
        self.client.post(url, payload)
        self.assertEqual(
            Submission.objects.filter(task=self.choice_task).count(), 1,
        )

    def test_solve_choice_wrong(self):
        wrong = self.choice_task.answer_options.filter(is_correct=False).first()
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.choice_task.pk]),
            {'answer_option': wrong.pk},
        )
        sub = Submission.objects.get(task=self.choice_task)
        self.assertEqual(sub.status, Submission.Status.INCORRECT)

    def test_solve_short_answer(self):
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.short_task.pk]),
            {'answer_text': ' 42 '},
        )
        sub = Submission.objects.get(task=self.short_task)
        self.assertEqual(sub.status, Submission.Status.CORRECT)
        self.assertEqual(sub.answer_text, ' 42 ')

    def test_short_answer_earns_points(self):
        self.short_task.points = 5
        self.short_task.save(update_fields=['points'])
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.short_task.pk]),
            {'answer_text': '42'},
        )
        sub = Submission.objects.get(task=self.short_task)
        self.assertEqual(sub.score, Decimal('5.00'))
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.short_task.pk]),
            {'answer_text': '7'},
        )
        sub = Submission.objects.filter(task=self.short_task).latest('created_at')
        self.assertEqual(sub.score, Decimal('0.00'))

    def test_solve_programming_ok(self):
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.prog_task.pk]),
            {'code': 'a, b = map(int, input().split())\nprint(a + b)\n'},
        )
        sub = Submission.objects.get(task=self.prog_task)
        self.assertEqual(sub.status, Submission.Status.OK, sub.details)

    def test_solve_programming_wa(self):
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.prog_task.pk]),
            {'code': 'print(0)\n'},
        )
        sub = Submission.objects.get(task=self.prog_task)
        self.assertEqual(sub.status, Submission.Status.WA)

    def test_solve_programming_hidden_test_does_not_leak_expected_output(self):
        TaskTestCase.objects.create(
            task=self.prog_task, input_data='10 10\n',
            expected_output='secret-hidden-answer', is_public=False,
        )
        code = (
            'a, b = map(int, input().split())\n'
            'print(a + b if a == 2 else 0)\n'
        )
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.prog_task.pk]),
            {'code': code},
        )
        sub = Submission.objects.get(task=self.prog_task)
        self.assertEqual(sub.status, Submission.Status.WA)
        self.assertIn('Тест Скрытый: неправильный ответ', sub.details)
        self.assertNotIn('secret-hidden-answer', sub.details)

    def test_solve_programming_disabled_sandbox_does_not_run_code(self):
        with override_settings(SANDBOX_ALLOW_SUBPROCESS=False):
            self.client.post(
                reverse('solve_task', args=[self.assignment.pk, self.prog_task.pk]),
                {'code': 'print(5)\n'},
            )
        sub = Submission.objects.get(task=self.prog_task)
        self.assertEqual(sub.status, Submission.Status.RE)
        self.assertIn('недоступно', sub.details)

    def test_solve_programming_without_tests_is_not_accepted(self):
        bare_task = Task.objects.create(
            title='Без тестов', type=Task.Type.PROGRAMMING, author=self.teacher,
        )
        self.assignment.tasks.add(bare_task)
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, bare_task.pk]),
            {'code': 'print(1)\n'},
        )
        sub = Submission.objects.get(task=bare_task)
        self.assertEqual(sub.status, Submission.Status.WA)
        self.assertIn('не настроены тесты', sub.details)

    def test_solve_gap_correct(self):
        response = self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '9'},
        )
        self.assertEqual(response.status_code, 302)
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.status, Submission.Status.CORRECT)
        self.assertEqual(sub.gap_answers, {'1': '4', '2': '9'})

    def test_solve_gap_incorrect(self):
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '8'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.status, Submission.Status.INCORRECT)
        self.assertEqual(sub.gap_answers, {'1': '4', '2': '8'})

    def test_solve_gap_accepts_any_listed_answer(self):
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': 'Четыре', 'gap_2': '9'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.status, Submission.Status.CORRECT)

    def test_gap_case_sensitive_when_enabled(self):
        self.gap_task.case_sensitive = True
        self.gap_task.save(update_fields=['case_sensitive'])
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': 'Четыре', 'gap_2': '9'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.status, Submission.Status.INCORRECT)

    def test_gap_hides_cell_results_by_default(self):
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '8'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.details, '')

    def test_gap_shows_cell_results_when_enabled(self):
        self.gap_task.show_cell_results = True
        self.gap_task.save(update_fields=['show_cell_results'])
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '8'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertIn('Пропуск 1: верно', sub.details)
        self.assertIn('Пропуск 2: неверно', sub.details)
        response = self.client.get(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
        )
        self.assertContains(response, 'is-valid')
        self.assertContains(response, 'is-invalid')

    def test_gap_full_score_without_cell_scoring(self):
        self.gap_task.points = 3
        self.gap_task.save(update_fields=['points'])
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '8'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.score, Decimal('0.00'))
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '9'},
        )
        sub = Submission.objects.filter(task=self.gap_task).latest('created_at')
        self.assertEqual(sub.score, Decimal('3.00'))

    def test_gap_partial_score_when_cell_scoring_enabled(self):
        self.gap_task.points = 4
        self.gap_task.score_by_cells = True
        self.gap_task.save(update_fields=['points', 'score_by_cells'])
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '8'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.status, Submission.Status.INCORRECT)
        self.assertEqual(sub.score, Decimal('2.00'))

    def test_gap_two_answers_one_correct_gives_one_point(self):
        self.gap_task.points = 2
        self.gap_task.score_by_cells = False
        self.gap_task.save(update_fields=['points', 'score_by_cells'])
        self.client.post(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
            {'gap_1': '4', 'gap_2': '8'},
        )
        sub = Submission.objects.get(task=self.gap_task)
        self.assertEqual(sub.status, Submission.Status.INCORRECT)
        self.assertEqual(sub.score, Decimal('1.00'))

    def test_solve_page_renders_gap_inputs(self):
        response = self.client.get(
            reverse('solve_task', args=[self.assignment.pk, self.gap_task.pk]),
        )
        self.assertContains(response, 'name="gap_1"')
        self.assertContains(response, 'name="gap_2"')
        self.assertContains(response, 'Введите или скопируйте свой ответ в поля таблицы')
        self.assertContains(response, 'Сохранить ответ')
        self.assertContains(response, 'Очистить')
        self.assertNotContains(response, 'Пропуск 1')
        self.assertContains(response, "addEventListener('paste'")

    def test_gap_grid_without_breaks_is_single_row(self):
        from assignments.views import _gap_block_items, _gap_grid

        grid = _gap_grid(_gap_block_items(self.gap_task))
        self.assertEqual(grid['columns'], [1, 2])
        self.assertEqual(len(grid['rows']), 1)
        self.assertEqual(
            [cell['number'] for cell in grid['rows'][0]['cells']],
            [1, 2],
        )

    def test_gap_grid_starts_new_row_after_br(self):
        from assignments.views import _gap_block_items, _gap_grid

        text_block = self.gap_task.blocks.get(order=2)
        text_block.text = ', а 3 × 3 = <br>'
        text_block.save(update_fields=['text'])
        grid = _gap_grid(_gap_block_items(self.gap_task))
        self.assertEqual(grid['columns'], [1])
        self.assertEqual([row['number'] for row in grid['rows']], [1, 2])
        self.assertEqual(
            [[cell['number'] for cell in row['cells']] for row in grid['rows']],
            [[1], [2]],
        )

    def test_teacher_grades_image(self):
        sub = Submission.objects.create(
            assignment=self.assignment, task=self.gap_task,
            student=self.student, status=Submission.Status.PENDING,
        )
        self.client.force_login(self.teacher)
        self.client.post(reverse('grade_submission', args=[sub.pk]), {'action': 'accepted'})
        sub.refresh_from_db()
        self.assertEqual(sub.status, Submission.Status.ACCEPTED)
        self.assertEqual(sub.graded_by, self.teacher)

    def test_other_teacher_cannot_grade_submission(self):
        sub = Submission.objects.create(
            assignment=self.assignment, task=self.gap_task,
            student=self.student, status=Submission.Status.PENDING,
        )
        other_teacher = User.objects.create_user(
            username='other_teacher', password='pass12345',
            role=User.Role.TEACHER,
        )
        self.client.force_login(other_teacher)
        response = self.client.post(
            reverse('grade_submission', args=[sub.pk]), {'action': 'accepted'},
        )
        self.assertEqual(response.status_code, 404)
        sub.refresh_from_db()
        self.assertEqual(sub.status, Submission.Status.PENDING)
        self.assertIsNone(sub.graded_by)

    def test_grade_page_shows_attempt_numbers(self):
        first = Submission.objects.create(
            assignment=self.assignment, task=self.gap_task,
            student=self.student, status=Submission.Status.PENDING,
        )
        Submission.objects.filter(pk=first.pk).update(
            created_at=timezone.now() - timedelta(minutes=1),
        )
        Submission.objects.create(
            assignment=self.assignment, task=self.gap_task,
            student=self.student, status=Submission.Status.PENDING,
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('assignment_grade', args=[self.assignment.pk]),
        )
        self.assertContains(response, 'Попытка №1')
        self.assertContains(response, 'Попытка №2')

    def test_my_assignments_query_count_is_stable(self):
        self.client.force_login(self.student)
        with CaptureQueriesContext(connection) as single:
            self.client.get(reverse('my_assignments'))
        extra_task = Task.objects.create(title='Ещё', author=self.teacher)
        for index in range(4):
            extra = Assignment.objects.create(
                title=f'ДЗ {index}', author=self.teacher,
                class_group=self.class_group,
            )
            extra.tasks.set([extra_task])
        with CaptureQueriesContext(connection) as multiple:
            self.client.get(reverse('my_assignments'))
        self.assertEqual(len(single), len(multiple))

    def test_teacher_only_views(self):
        self.client.force_login(self.student)
        for url_name, args in [
            ('class_list', []),
            ('class_create', []),
            ('assignment_create', []),
            ('assignment_list', []),
        ]:
            response = self.client.get(reverse(url_name, args=args))
            self.assertRedirects(response, reverse('home'))


class AssignmentCreateViewTests(DjangoTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username='teacher', password='pass12345', role=User.Role.TEACHER,
        )
        self.student = User.objects.create_user(
            username='student', password='pass12345', role=User.Role.STUDENT,
        )
        self.task = Task.objects.create(title='Задача', author=self.teacher)
        self.lesson = Lesson.objects.create(title='Урок', author=self.teacher)
        LessonTask.objects.create(lesson=self.lesson, task=self.task, order=1)
        self.class_group = ClassGroup.objects.create(title='9Б', teacher=self.teacher)
        self.class_group.students.set([self.student])
        self.client.force_login(self.teacher)

    def test_create_assignment_via_form(self):
        response = self.client.post(reverse('assignment_create'), {
            'title': 'ДЗ 2',
            'description': '',
            'class_group': self.class_group.pk,
            'students': [],
            'tasks': [self.task.pk],
            'lesson': '',
            'deadline': '2026-12-31T18:00',
        })
        assignment = Assignment.objects.get(title='ДЗ 2')
        self.assertRedirects(response, reverse('assignment_detail', args=[assignment.pk]))
        self.assertEqual(assignment.tasks.count(), 1)
        self.assertEqual(assignment.deadline.year, 2026)

    def test_create_assignment_requires_target(self):
        response = self.client.post(reverse('assignment_create'), {
            'title': 'Без класса',
            'class_group': '',
            'students': [],
            'tasks': [self.task.pk],
            'lesson': '',
            'deadline': '',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Assignment.objects.filter(title='Без класса').exists())


class SubmissionEnteredAnswerTests(DjangoTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username='ea_teacher', password='pass12345',
            role=User.Role.TEACHER,
        )
        self.student = User.objects.create_user(
            username='ea_student', password='pass12345',
            role=User.Role.STUDENT,
        )
        self.task = Task.objects.create(
            title='Задача', author=self.teacher,
        )

    def make_submission(self, **kwargs):
        return Submission.objects.create(
            task=self.task, student=self.student, **kwargs,
        )

    def test_short_answer(self):
        submission = self.make_submission(answer_text=' 42 ')
        self.assertEqual(submission.entered_answer, ' 42 ')

    def test_gap_answers_are_sorted_and_empties_skipped(self):
        submission = self.make_submission(
            gap_answers={'2': '9', '1': '4', '3': '', '10': '1'},
        )
        self.assertEqual(submission.entered_answer, '4, 9, 1')

    def test_choice_answer(self):
        option = AnswerOption.objects.create(
            task=self.task, text='Вариант А', is_correct=True,
        )
        submission = self.make_submission(answer_option=option)
        self.assertEqual(submission.entered_answer, 'Вариант А')

    def test_code_answer(self):
        submission = self.make_submission(code='print(1)')
        self.assertEqual(submission.entered_answer, 'print(1)')

    def test_empty_answer(self):
        submission = self.make_submission()
        self.assertEqual(submission.entered_answer, '')


class AnonymousAccessTests(DjangoTestCase):
    def test_my_assignments_requires_login(self):
        response = self.client.get(reverse('my_assignments'))
        self.assertRedirects(
            response,
            f'{reverse("account_login")}?next={reverse("my_assignments")}',
        )

    def test_solve_views_require_login(self):
        for url in (
            reverse('assignment_solve', args=[1]),
            reverse('solve_task', args=[1, 1]),
        ):
            response = self.client.get(url)
            self.assertRedirects(response, f'{reverse("account_login")}?next={url}')


class TaskPreviewTests(DjangoTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username='teacher', password='pass12345', role=User.Role.TEACHER,
        )
        self.student = User.objects.create_user(
            username='student', password='pass12345', role=User.Role.STUDENT,
        )
        self.task = Task.objects.create(
            title='Выбор', type=Task.Type.TEXT, author=self.teacher,
            answer_mode=Task.AnswerMode.CHOICE,
        )
        self.option = AnswerOption.objects.create(
            task=self.task, text='8', is_correct=True, order=0,
        )

    def test_teacher_previews_own_task_as_student(self):
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('task_preview', args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Просмотр как ученик')
        self.assertContains(response, self.option.text)
        self.assertContains(response, 'disabled')
        self.assertNotContains(response, 'Отправить')

    def test_student_cannot_preview_task(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('task_preview', args=[self.task.pk]))
        self.assertRedirects(response, reverse('home'))

    def test_other_teacher_cannot_preview_task(self):
        other = User.objects.create_user(
            username='other_teacher', password='pass12345', role=User.Role.TEACHER,
        )
        self.client.force_login(other)
        response = self.client.get(reverse('task_preview', args=[self.task.pk]))
        self.assertEqual(response.status_code, 404)


class ClassCourseTests(DjangoTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username='teacher', password='pass12345', role=User.Role.TEACHER,
        )
        self.student = User.objects.create_user(
            username='student', password='pass12345', role=User.Role.STUDENT,
        )
        self.course = Course.objects.create(title='Курс ЕГЭ', author=self.teacher)
        self.other_course = Course.objects.create(
            title='Другой курс', author=self.teacher,
        )

    def test_class_create_binds_course(self):
        self.client.force_login(self.teacher)
        response = self.client.post(reverse('class_create'), {
            'title': '9А',
            'course': self.course.pk,
        })
        class_group = ClassGroup.objects.get(title='9А')
        self.assertRedirects(
            response, reverse('class_detail', args=[class_group.pk]),
        )
        self.assertEqual(class_group.course, self.course)

    def test_class_create_prefills_course_from_query(self):
        self.client.force_login(self.teacher)
        response = self.client.get(
            f'{reverse("class_create")}?course={self.course.pk}',
        )
        self.assertEqual(response.context['form'].initial['course'], self.course)

    def test_student_home_lists_course_from_class(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        class_group.students.add(self.student)
        self.client.force_login(self.student)
        response = self.client.get(reverse('home'))
        self.assertContains(response, self.course.title)
        self.assertNotContains(response, self.other_course.title)

    def test_invite_signup_auto_joins_class_after_email_confirmation(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        invite_url = reverse('class_join', args=[class_group.invite_token])
        client = self.client_class()
        response = client.get(invite_url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('account_login')))
        self.assertEqual(
            client.session.get(PENDING_CLASS_INVITE_SESSION_KEY),
            str(class_group.invite_token),
        )
        login_page = client.get(response.url)
        self.assertContains(login_page, reverse('account_signup'))
        self.assertContains(
            login_page,
            f'{reverse("account_signup")}?invite={class_group.invite_token}',
        )
        signup_url = reverse('account_signup')
        response = client.post(signup_url, {
            'email': 'invited@example.com',
            'first_name': 'Иван',
            'last_name': 'Приглашённый',
            'password1': 'supersecret99',
            'password2': 'supersecret99',
        })
        self.assertRedirects(
            response, reverse('account_email_verification_sent'),
        )
        user = User.objects.get(email='invited@example.com')
        self.assertEqual(user.role, User.Role.STUDENT)
        self.assertFalse(class_group.students.filter(pk=user.pk).exists())

        match = re.search(r'https?://\S+', mail.outbox[-1].body)
        self.assertIsNotNone(match)
        confirm_path = urlparse(match.group(0)).path
        confirm_page = client.get(confirm_path)
        self.assertEqual(confirm_page.status_code, 200)
        response = client.post(confirm_path, follow=True)
        self.assertTrue(class_group.students.filter(pk=user.pk).exists())
        self.assertEqual(
            response.request['PATH_INFO'],
            reverse('course_learn', args=[self.course.pk]),
        )

    def test_invite_token_survives_lost_session_before_signup(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        invite_url = reverse('class_join', args=[class_group.invite_token])
        first_client = self.client_class()
        response = first_client.get(invite_url)
        login_page = first_client.get(response.url)
        signup_url = (
            f'{reverse("account_signup")}?invite={class_group.invite_token}'
        )
        self.assertContains(login_page, signup_url)

        signup_client = self.client_class()
        signup_page = signup_client.get(signup_url)
        self.assertContains(
            signup_page,
            f'name="pending_invite" value="{class_group.invite_token}"',
        )
        response = signup_client.post(signup_url, {
            'email': 'lost_session@example.com',
            'first_name': 'Иван',
            'last_name': 'Приглашённый',
            'password1': 'supersecret99',
            'password2': 'supersecret99',
            'pending_invite': str(class_group.invite_token),
        })
        self.assertRedirects(
            response, reverse('account_email_verification_sent'),
        )
        user = User.objects.get(email='lost_session@example.com')
        self.assertEqual(
            user.pending_class_invite_token, class_group.invite_token,
        )

    def test_signup_ignores_invalid_pending_invite(self):
        client = self.client_class()
        response = client.post(
            reverse('account_signup') + '?invite=not-a-uuid',
            {
                'email': 'invalid_invite@example.com',
                'first_name': 'Иван',
                'last_name': 'Приглашённый',
                'password1': 'supersecret99',
                'password2': 'supersecret99',
                'pending_invite': 'not-a-uuid',
            },
        )
        self.assertRedirects(
            response, reverse('account_email_verification_sent'),
        )
        user = User.objects.get(email='invalid_invite@example.com')
        self.assertIsNone(user.pending_class_invite_token)

    def test_invite_signup_auto_joins_when_email_confirmed_in_other_browser(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        invite_url = reverse('class_join', args=[class_group.invite_token])
        signup_client = self.client_class()
        signup_client.get(invite_url)
        signup_client.post(reverse('account_signup'), {
            'email': 'invited_other_browser@example.com',
            'first_name': 'Иван',
            'last_name': 'Приглашённый',
            'password1': 'supersecret99',
            'password2': 'supersecret99',
        })
        user = User.objects.get(email='invited_other_browser@example.com')
        self.assertEqual(
            user.pending_class_invite_token, class_group.invite_token,
        )
        match = re.search(r'https?://\S+', mail.outbox[-1].body)
        self.assertIsNotNone(match)
        confirm_path = urlparse(match.group(0)).path

        confirm_client = self.client_class()
        confirm_page = confirm_client.get(confirm_path)
        self.assertEqual(confirm_page.status_code, 200)
        response = confirm_client.post(confirm_path)
        self.assertRedirects(response, reverse('account_login'))
        self.assertFalse(class_group.students.filter(pk=user.pk).exists())
        response = confirm_client.post(reverse('account_login'), {
            'login': 'invited_other_browser@example.com',
            'password': 'supersecret99',
        }, follow=True)
        self.assertTrue(class_group.students.filter(pk=user.pk).exists())
        self.assertEqual(
            response.request['PATH_INFO'],
            reverse('course_learn', args=[self.course.pk]),
        )
        user.refresh_from_db()
        self.assertIsNone(user.pending_class_invite_token)

    def test_pending_invite_auto_joins_on_home_after_login(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9Б',
        )
        invite_url = reverse('class_join', args=[class_group.invite_token])
        client = self.client_class()
        client.get(invite_url)
        user = User.objects.create_user(
            username='invited_existing', password='pass12345',
            role=User.Role.STUDENT,
        )
        client.force_login(user)
        response = client.get(reverse('home'))
        self.assertRedirects(
            response, reverse('course_learn', args=[self.course.pk]),
        )
        self.assertTrue(class_group.students.filter(pk=user.pk).exists())
        self.assertIsNone(client.session.get(PENDING_CLASS_INVITE_SESSION_KEY))

    def test_join_by_invite_grants_course_access(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        self.client.force_login(self.student)
        url = reverse('class_join', args=[class_group.invite_token])
        response = self.client.get(url)
        self.assertContains(response, 'Вступить в класс?')
        self.assertFalse(class_group.students.filter(pk=self.student.pk).exists())
        response = self.client.post(url)
        self.assertRedirects(
            response, reverse('course_learn', args=[self.course.pk]),
        )
        self.assertTrue(class_group.students.filter(pk=self.student.pk).exists())
        response = self.client.get(
            reverse('course_learn', args=[self.course.pk]),
        )
        self.assertEqual(response.status_code, 200)

    def test_invite_confirmation_does_not_join_without_consent(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('class_join', args=[class_group.invite_token]),
        )
        self.assertContains(response, 'Вступить в класс?')
        self.assertContains(response, 'Нет')
        self.assertFalse(class_group.students.filter(pk=self.student.pk).exists())

    def _expire_invite(self, class_group, days=15):
        ClassGroup.objects.filter(pk=class_group.pk).update(
            invite_created_at=timezone.now() - timedelta(days=days),
        )
        class_group.refresh_from_db()

    def test_expired_invite_is_rejected(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        self._expire_invite(class_group)
        self.client.force_login(self.student)
        url = reverse('class_join', args=[class_group.invite_token])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 410)
        self.assertContains(response, 'Ссылка устарела', status_code=410)
        response = self.client.post(url)
        self.assertEqual(response.status_code, 410)
        self.assertFalse(class_group.students.filter(pk=self.student.pk).exists())

    def test_regenerate_invite_restores_access(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        old_token = class_group.invite_token
        self._expire_invite(class_group)
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse('class_regenerate_invite', args=[class_group.pk]),
        )
        self.assertRedirects(
            response,
            f'{reverse("class_detail", args=[class_group.pk])}?tab=students',
        )
        class_group.refresh_from_db()
        self.assertNotEqual(class_group.invite_token, old_token)
        self.assertFalse(class_group.invite_is_expired)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('class_join', args=[class_group.invite_token]),
        )
        self.assertEqual(response.status_code, 200)

    def test_student_cannot_regenerate_invite(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        old_token = class_group.invite_token
        self.client.force_login(self.student)
        response = self.client.post(
            reverse('class_regenerate_invite', args=[class_group.pk]),
        )
        self.assertRedirects(response, reverse('home'))
        class_group.refresh_from_db()
        self.assertEqual(class_group.invite_token, old_token)

    @override_settings(CLASS_INVITE_TTL_DAYS=0)
    def test_invite_without_ttl_never_expires(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        self._expire_invite(class_group, days=3650)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('class_join', args=[class_group.invite_token]),
        )
        self.assertEqual(response.status_code, 200)

    def test_teacher_sees_course_classes_on_course_page(self):
        ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('course_detail', args=[self.course.pk]))
        self.assertContains(response, 'Классы курса')
        self.assertContains(response, '9А')

    def test_class_page_has_sections_and_module_tasks(self):
        module = CourseModule.objects.create(
            course=self.course, title='Модуль', order=1,
        )
        lesson = Lesson.objects.create(
            module=module, title='Урок', author=self.teacher, order=1,
        )
        task = Task.objects.create(title='Задача', author=self.teacher)
        LessonTask.objects.create(lesson=lesson, task=task, order=1)
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        class_group.students.add(self.student)
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_detail', args=[class_group.pk]),
        )
        self.assertEqual(response.context['active_tab'], 'grades')
        self.assertContains(response, 'Настройки класса')
        self.assertContains(response, 'Оценки и решения')
        self.assertContains(response, 'Учащиеся (1)')
        self.assertContains(response, 'Модуль')
        self.assertContains(response, '1.1')
        self.assertContains(response, 'Урок')
        self.assertContains(response, 'task-square')
        self.assertContains(response, 'title="Задача"')
        self.assertContains(
            response, reverse('class_gradebook', args=[class_group.pk]),
        )

    def test_class_page_opens_requested_tab(self):
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            f'{reverse("class_detail", args=[class_group.pk])}?tab=students',
        )
        self.assertEqual(response.context['active_tab'], 'students')

    def _task_submissions_setup(self):
        bank = TaskBank.objects.create(name='Банк', author=self.teacher)
        topic = Topic.objects.create(bank=bank, name='Тема 1', order=1)
        module = CourseModule.objects.create(
            course=self.course, title='Модуль', order=1,
        )
        lesson = Lesson.objects.create(
            module=module, title='Урок', author=self.teacher, order=1,
        )
        task = Task.objects.create(
            title='Текстовая задача', author=self.teacher, topic=topic,
        )
        LessonTask.objects.create(lesson=lesson, task=task, order=1)
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        class_group.students.add(self.student)
        return class_group, lesson, task

    def test_class_task_square_shows_topic_and_links_to_submissions(self):
        class_group, lesson, task = self._task_submissions_setup()
        submission = Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.CORRECT, score=1,
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_detail', args=[class_group.pk]),
        )
        self.assertContains(
            response,
            reverse('class_task_submissions', args=[
                class_group.pk, lesson.pk, task.pk,
            ]),
        )
        self.assertContains(response, 'title="Текстовая задача">1</a>')

        response = self.client.get(
            reverse('class_task_submissions', args=[
                class_group.pk, lesson.pk, task.pk,
            ]),
        )
        self.assertContains(response, 'Решения задач урока')
        self.assertContains(response, 'Урок')
        self.assertContains(response, '9А')
        self.assertContains(response, 'Шаг 1')
        self.assertContains(response, f'#{submission.pk}')

    def test_task_submissions_search_by_name(self):
        class_group, lesson, task = self._task_submissions_setup()
        Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.CORRECT,
        )
        self.client.force_login(self.teacher)
        url = reverse('class_task_submissions', args=[
            class_group.pk, lesson.pk, task.pk,
        ])
        response = self.client.get(f'{url}?q=никого')
        self.assertContains(response, 'Решений пока нет.')
        response = self.client.get(f'{url}?q=student')
        self.assertContains(response, 'student')

    def test_class_gradebook_shows_cells_and_totals(self):
        other_student = User.objects.create_user(
            username='other_student', password='pass12345',
            role=User.Role.STUDENT,
        )
        bank = TaskBank.objects.create(name='Банк', author=self.teacher)
        topic = Topic.objects.create(bank=bank, name='Тема 1', order=1)
        module = CourseModule.objects.create(
            course=self.course, title='Модуль', order=1,
        )
        lesson = Lesson.objects.create(
            module=module, title='Урок', author=self.teacher, order=1,
        )
        solved_task = Task.objects.create(
            title='Решённая', author=self.teacher, topic=topic, points=2,
        )
        failed_task = Task.objects.create(
            title='Не решённая', author=self.teacher, topic=topic, points=1,
        )
        LessonTask.objects.create(lesson=lesson, task=solved_task, order=1)
        LessonTask.objects.create(lesson=lesson, task=failed_task, order=2)
        class_group = ClassGroup.objects.create(
            teacher=self.teacher, course=self.course, title='9А',
        )
        class_group.students.set([self.student, other_student])
        Submission.objects.create(
            lesson=lesson, task=solved_task, student=self.student,
            status=Submission.Status.CORRECT, score=2,
        )
        Submission.objects.create(
            lesson=lesson, task=failed_task, student=self.student,
            status=Submission.Status.INCORRECT, score=0,
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_gradebook', args=[class_group.pk]),
        )
        self.assertContains(response, 'Табель успеваемости')
        self.assertContains(response, 'Q1')
        self.assertContains(response, 'Q2')
        self.assertContains(response, 'Max:')
        self.assertContains(response, '—')
        self.assertEqual(response.context['max_total'], 3)
        rows = {
            row['student'].username: row
            for row in response.context['student_rows']
        }
        self.assertEqual(
            [cell['state'] for cell in rows['student']['lessons'][0]],
            ['solved', 'failed'],
        )
        self.assertEqual(rows['student']['total'], Decimal('2'))
        self.assertEqual(
            [
                cell['state']
                for cell in rows['other_student']['lessons'][0]
            ],
            ['none', 'none'],
        )
        self.assertEqual(rows['other_student']['total'], Decimal('0'))

        response = self.client.get(
            f'{reverse("class_gradebook", args=[class_group.pk])}?q=other',
        )
        self.assertEqual(
            [row['student'].username for row in response.context['student_rows']],
            ['other_student'],
        )

    def test_gradebook_marks_partial_and_failed_cells(self):
        class_group, lesson, partial_task = self._task_submissions_setup()
        partial_task.points = 2
        partial_task.save(update_fields=['points'])
        failed_task = Task.objects.create(
            title='Провальная', author=self.teacher, points=1,
        )
        LessonTask.objects.create(lesson=lesson, task=failed_task, order=2)
        Submission.objects.create(
            lesson=lesson, task=partial_task, student=self.student,
            status=Submission.Status.INCORRECT, score=0,
        )
        Submission.objects.create(
            lesson=lesson, task=partial_task, student=self.student,
            status=Submission.Status.INCORRECT, score=1,
        )
        Submission.objects.create(
            lesson=lesson, task=failed_task, student=self.student,
            status=Submission.Status.INCORRECT, score=0,
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_gradebook', args=[class_group.pk]),
        )
        rows = {
            row['student'].username: row
            for row in response.context['student_rows']
        }
        cells = rows[self.student.username]['lessons'][0]
        self.assertEqual(
            [cell['state'] for cell in cells], ['partial', 'failed'],
        )
        self.assertEqual(
            [cell['score'] for cell in cells],
            [Decimal('1.00'), Decimal('0.00')],
        )
        self.assertEqual(rows[self.student.username]['total'], Decimal('1.00'))
        self.assertContains(response, 'grade-cell partial')
        self.assertContains(response, 'grade-cell failed')
        self.assertContains(response, '.grade-cell.partial')
        self.assertContains(response, '.grade-cell.failed')
        self.assertContains(response, 'grade-cell-link')

        # В списке решений и модалке частичный ответ тоже отмечается жёлтой точкой.
        task_page = self.client.get(
            reverse('class_task_submissions', args=[
                class_group.pk, lesson.pk, partial_task.pk,
            ]),
        )
        self.assertContains(task_page, 'status-dot partial')
        modal = self.client.get(
            reverse('class_gradebook_submissions', args=[
                class_group.pk, self.student.pk, partial_task.pk,
            ]),
        )
        self.assertContains(modal, 'status-dot partial')

    def test_gradebook_cells_link_to_task_submissions_page(self):
        class_group, lesson, task = self._task_submissions_setup()
        submission = Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.CORRECT, score=1, answer_text='42',
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_gradebook', args=[class_group.pk]),
        )
        url = reverse('class_task_submissions', args=[
            class_group.pk, lesson.pk, task.pk,
        ])
        self.assertContains(response, f'{url}?q=id:{self.student.pk}')
        self.assertContains(response, 'grade-cell-link')

        response = self.client.get(f'{url}?q=id:{self.student.pk}')
        self.assertContains(response, f'#{submission.pk}')
        self.assertContains(response, 'Решения задач урока')
        self.assertContains(response, 'Шаг 1')
        self.assertContains(response, 'Введённый ответ')
        self.assertContains(response, '42')

    def test_task_submissions_shows_entered_answer_column(self):
        class_group, lesson, task = self._task_submissions_setup()
        Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.INCORRECT, score=0,
            answer_text='пкуп',
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_task_submissions', args=[
                class_group.pk, lesson.pk, task.pk,
            ]),
        )
        self.assertContains(response, 'Введённый ответ')
        self.assertContains(response, 'submission-answer')
        self.assertContains(response, 'пкуп')

    def test_task_submissions_id_filter_matches_only_selected_student(self):
        class_group, lesson, task = self._task_submissions_setup()
        other = User.objects.create_user(
            username='other_student', password='pass12345',
            role=User.Role.STUDENT,
            email=f'{self.student.pk}9@example.com',
        )
        class_group.students.add(other)
        first = Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.CORRECT, score=1,
            answer_text='first-answer',
        )
        second = Submission.objects.create(
            lesson=lesson, task=task, student=other,
            status=Submission.Status.INCORRECT, score=0,
            answer_text='second-answer',
        )
        self.client.force_login(self.teacher)
        url = reverse('class_task_submissions', args=[
            class_group.pk, lesson.pk, task.pk,
        ])
        response = self.client.get(f'{url}?q=id:{self.student.pk}')
        self.assertContains(response, f'#{first.pk}</span>')
        self.assertNotContains(response, f'#{second.pk}</span>')
        self.assertContains(response, 'first-answer')
        self.assertNotContains(response, 'second-answer')
        self.assertContains(response, f'value="id:{self.student.pk}"')

    def test_gradebook_modal_lists_all_student_attempts_with_answers(self):
        class_group, lesson, task = self._task_submissions_setup()
        first = Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.INCORRECT, score=0,
            answer_text='wrong-answer',
        )
        second = Submission.objects.create(
            lesson=lesson, task=task, student=self.student,
            status=Submission.Status.CORRECT, score=1,
            answer_text='right-answer',
        )
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse('class_gradebook_submissions', args=[
                class_group.pk, self.student.pk, task.pk,
            ]),
        )
        self.assertContains(response, f'#{first.pk}')
        self.assertContains(response, f'#{second.pk}')
        self.assertContains(response, 'Введённый ответ')
        self.assertContains(response, 'wrong-answer')
        self.assertContains(response, 'right-answer')

    def test_gradebook_modal_hidden_from_other_teacher(self):
        class_group, _lesson, task = self._task_submissions_setup()
        other = User.objects.create_user(
            username='other_teacher', password='pass12345',
            role=User.Role.TEACHER,
        )
        self.client.force_login(other)
        response = self.client.get(
            reverse('class_gradebook_submissions', args=[
                class_group.pk, self.student.pk, task.pk,
            ]),
        )
        self.assertEqual(response.status_code, 404)
