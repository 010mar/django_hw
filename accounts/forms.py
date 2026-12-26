import random
import uuid
from typing import ClassVar

from allauth.account.forms import (
    AddEmailForm,
    ChangePasswordForm,
    ResetPasswordForm,
    ResetPasswordKeyForm,
    SignupForm,
)
from django import forms
from django.conf import settings
from django.utils.text import slugify

from .models import User

BOOTSTRAP_INPUT_CLASSES = {
    'email': 'form-control',
    'first_name': 'form-control',
    'last_name': 'form-control',
    'password1': 'form-control',
    'password2': 'form-control',
}


class CustomSignupForm(SignupForm):
    first_name = forms.CharField(
        label='Имя',
        max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    last_name = forms.CharField(
        label='Фамилия',
        max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    field_order: ClassVar[list[str]] = [
        'email', 'first_name', 'last_name', 'password1', 'password2',
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'username' in self.fields:
            del self.fields['username']
        for name, cls in BOOTSTRAP_INPUT_CLASSES.items():
            field = self.fields.get(name)
            if field:
                field.widget.attrs.setdefault('class', cls)

    def _generate_username(self):
        base = slugify(self.cleaned_data.get('first_name', '') + self.cleaned_data.get('last_name', ''))
        if not base:
            base = slugify(self.cleaned_data.get('email', '').split('@')[0])
        username = base
        while User.objects.filter(username=username).exists():
            username = f'{base}{random.randint(1000, 9999)}'
        return username

    def save(self, request):
        from assignments.invites import (
            PENDING_CLASS_INVITE_SESSION_KEY,
            PENDING_CLASS_INVITE_USER_FIELD,
        )

        self.username = self._generate_username()
        user = super().save(request)
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        user.role = User.Role.STUDENT
        update_fields = ['first_name', 'last_name', 'role']
        pending_invite = (
            request.POST.get('pending_invite')
            or request.GET.get('invite')
            or request.session.get(PENDING_CLASS_INVITE_SESSION_KEY)
        )
        if pending_invite:
            try:
                pending_invite = str(uuid.UUID(str(pending_invite)))
            except (TypeError, ValueError):
                pending_invite = ''
        if pending_invite:
            setattr(user, PENDING_CLASS_INVITE_USER_FIELD, pending_invite)
            update_fields.append(PENDING_CLASS_INVITE_USER_FIELD)
        user.save(update_fields=update_fields)
        return user


class CustomResetPasswordForm(ResetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        email = self.fields['email']
        email.widget.attrs.setdefault('class', 'form-control')
        email.widget.attrs.setdefault('autofocus', True)
        email.widget.attrs.setdefault('autocomplete', 'email')


class CustomResetPasswordKeyForm(ResetPasswordKeyForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('password1', 'password2'):
            field = self.fields.get(name)
            if field:
                field.widget.attrs.setdefault('class', 'form-control')
                field.widget.attrs.setdefault('autocomplete', 'new-password')


class CustomAddEmailForm(AddEmailForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        email = self.fields['email']
        email.widget.attrs.setdefault('class', 'form-control')
        email.widget.attrs.setdefault('autocomplete', 'email')


class CustomChangePasswordForm(ChangePasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('oldpassword', 'password1', 'password2'):
            field = self.fields.get(name)
            if field:
                field.widget.attrs.setdefault('class', 'form-control')


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields: ClassVar[list[str]] = ['first_name', 'last_name', 'avatar']
        widgets: ClassVar[dict] = {
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'avatar': forms.ClearableFileInput(
                attrs={'class': 'form-control', 'accept': 'image/*'}
            ),
        }

    def clean_avatar(self):
        avatar = self.cleaned_data.get('avatar')
        if not avatar:
            return avatar
        max_size = settings.MAX_AVATAR_SIZE
        if avatar.size > max_size:
            raise forms.ValidationError(
                f'Аватар не должен превышать {max_size // (1024 * 1024)} МБ.'
            )
        return avatar
