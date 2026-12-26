from django.contrib import messages

from .models import ClassGroup

PENDING_CLASS_INVITE_SESSION_KEY = 'pending_class_invite'
PENDING_CLASS_INVITE_USER_FIELD = 'pending_class_invite_token'


def clear_pending_class_invite(request, user=None):
    request.session.pop(PENDING_CLASS_INVITE_SESSION_KEY, None)
    if user is None and request.user.is_authenticated:
        user = request.user
    if user is not None and getattr(user, PENDING_CLASS_INVITE_USER_FIELD, None):
        setattr(user, PENDING_CLASS_INVITE_USER_FIELD, None)
        user.save(update_fields=[PENDING_CLASS_INVITE_USER_FIELD])


def _pending_tokens(request):
    tokens = []
    session_token = request.session.get(PENDING_CLASS_INVITE_SESSION_KEY)
    if session_token:
        tokens.append(str(session_token))
    stored_token = getattr(
        request.user, PENDING_CLASS_INVITE_USER_FIELD, None,
    ) if request.user.is_authenticated else None
    if stored_token and str(stored_token) not in tokens:
        tokens.append(str(stored_token))
    return tokens


def consume_pending_class_invite(request):
    tokens = _pending_tokens(request)
    if not tokens:
        return None
    if not request.user.is_authenticated or not request.user.is_student:
        return None
    request.session.pop(PENDING_CLASS_INVITE_SESSION_KEY, None)
    if getattr(request.user, PENDING_CLASS_INVITE_USER_FIELD, None):
        request.user.pending_class_invite_token = None
        request.user.save(update_fields=[PENDING_CLASS_INVITE_USER_FIELD])
    class_group = None
    for token in tokens:
        candidate = (
            ClassGroup.objects
            .select_related('course')
            .filter(invite_token=token)
            .first()
        )
        if candidate is not None and not candidate.invite_is_expired:
            class_group = candidate
            break
    if class_group is None:
        return None
    if class_group.students.filter(pk=request.user.pk).exists():
        messages.info(request, f'Вы уже в классе «{class_group.title}».')
    else:
        class_group.students.add(request.user)
        messages.success(
            request, f'Вы вступили в класс «{class_group.title}».',
        )
    return class_group
