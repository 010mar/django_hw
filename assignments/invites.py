from django.contrib import messages

from .models import ClassGroup

PENDING_CLASS_INVITE_SESSION_KEY = 'pending_class_invite'


def consume_pending_class_invite(request):
    token = request.session.get(PENDING_CLASS_INVITE_SESSION_KEY)
    if not token:
        return None
    if not request.user.is_authenticated or not request.user.is_student:
        return None
    class_group = (
        ClassGroup.objects
        .select_related('course')
        .filter(invite_token=token)
        .first()
    )
    request.session.pop(PENDING_CLASS_INVITE_SESSION_KEY, None)
    if class_group is None or class_group.invite_is_expired:
        return None
    if class_group.students.filter(pk=request.user.pk).exists():
        messages.info(request, f'Вы уже в классе «{class_group.title}».')
    else:
        class_group.students.add(request.user)
        messages.success(
            request, f'Вы вступили в класс «{class_group.title}».',
        )
    return class_group
