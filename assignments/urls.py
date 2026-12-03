from django.urls import path

from . import views

urlpatterns = [
    path('classes/', views.class_list, name='class_list'),
    path('classes/new/', views.class_create, name='class_create'),
    path('classes/<int:pk>/', views.class_detail, name='class_detail'),
    path('classes/<int:pk>/delete/', views.class_delete, name='class_delete'),
    path('classes/<int:pk>/gradebook/', views.class_gradebook, name='class_gradebook'),
    path(
        'classes/<int:pk>/gradebook/<int:student_id>/<int:task_id>/',
        views.class_gradebook_submissions,
        name='class_gradebook_submissions',
    ),
    path('classes/<int:pk>/add_student/', views.class_add_student, name='class_add_student'),
    path(
        'classes/<int:pk>/regenerate_invite/',
        views.class_regenerate_invite,
        name='class_regenerate_invite',
    ),
    path('classes/<int:pk>/remove_student/<int:user_id>/', views.class_remove_student, name='class_remove_student'),
    path(
        'classes/<int:pk>/lessons/<int:lesson_id>/tasks/<int:task_id>/',
        views.class_task_submissions,
        name='class_task_submissions',
    ),
    path('classes/join/<uuid:token>/', views.class_join, name='class_join'),
    path('assignments/', views.assignment_list, name='assignment_list'),
    path('assignments/new/', views.assignment_create, name='assignment_create'),
    path('assignments/<int:pk>/', views.assignment_detail, name='assignment_detail'),
    path('assignments/<int:pk>/delete/', views.assignment_delete, name='assignment_delete'),
    path('assignments/<int:pk>/grade/', views.assignment_grade, name='assignment_grade'),
    path('submissions/<int:submission_id>/grade/', views.grade_submission, name='grade_submission'),
    path('my/', views.my_assignments, name='my_assignments'),
    path('my/<int:pk>/', views.assignment_solve, name='assignment_solve'),
    path('my/<int:assignment_id>/<int:task_id>/', views.solve_task, name='solve_task'),
    path('tasks/<int:task_id>/preview/', views.task_preview, name='task_preview'),
]
