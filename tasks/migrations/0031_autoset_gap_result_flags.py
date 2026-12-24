from django.db import migrations


def autoset_gap_result_flags(apps, schema_editor):
    Task = apps.get_model('tasks', 'Task')
    TaskBlock = apps.get_model('tasks', 'TaskBlock')
    gap_counts = {}
    for task_id in TaskBlock.objects.filter(
        kind='gap',
    ).values_list('task_id', flat=True):
        gap_counts[task_id] = gap_counts.get(task_id, 0) + 1
    show_ids = []
    score_ids = []
    for task_id, points in Task.objects.filter(
        pk__in=gap_counts.keys(),
    ).values_list('pk', 'points'):
        gap_count = gap_counts[task_id]
        if gap_count <= 1:
            continue
        show_ids.append(task_id)
        if points == gap_count:
            score_ids.append(task_id)
    if show_ids:
        Task.objects.filter(pk__in=show_ids).update(show_cell_results=True)
    if score_ids:
        Task.objects.filter(pk__in=score_ids).update(score_by_cells=True)


class Migration(migrations.Migration):

    dependencies = [
        ('tasks', '0030_alter_taskattachment_file'),
    ]

    operations = [
        migrations.RunPython(
            autoset_gap_result_flags, migrations.RunPython.noop,
        ),
    ]
