"""Account self-service: password reset by emailed code, password change, profile, and the public
certificate verification setting. Paths and payloads match what the Integritas site sends."""
import secrets
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db import transaction
from django.utils import timezone
from rest_framework import permissions, status, views
from rest_framework.authtoken.models import Token
from rest_framework.response import Response

from .emails import email_configured, send_password_reset_code
from .models import PasswordResetCode, Profile, User
from .serializers import UserSerializer

CODE_MINUTES = 30
MAX_CODE_ATTEMPTS = 5
GENERIC_SENT = "If an account exists for that address, a reset code is on its way. It expires in 30 minutes."
BAD_CODE = "The code is not valid or has expired. Request a new code and try again."


def _error(message, code=status.HTTP_422_UNPROCESSABLE_ENTITY, **extra):
    return Response({'message': message, **extra}, status=code)


def _password_problems(password, confirmation, user=None):
    """The first problem with a new password, or None."""
    if not password:
        return "Enter a new password."
    if password != confirmation:
        return "The two passwords do not match."
    try:
        validate_password(password, user=user)
    except ValidationError as e:
        return " ".join(e.messages)
    return None


class ForgotPasswordView(views.APIView):
    """POST /auth/password/forgot {email}: emails a six-digit code. The answer is the same whether or
    not the address has an account, so the form cannot be used to find out who is registered."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = 'password_reset'

    def post(self, request):
        email = str(request.data.get('email') or '').strip()
        try:
            validate_email(email)
        except ValidationError:
            return _error("Enter a valid email address.")
        if not email_configured():
            return _error("Password reset by email is not available yet. Contact support to reset your password.",
                          status.HTTP_503_SERVICE_UNAVAILABLE)

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user:
            code = f"{secrets.randbelow(1_000_000):06d}"
            with transaction.atomic():
                # One live code per account: a new request replaces any earlier code
                PasswordResetCode.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
                PasswordResetCode.objects.create(
                    user=user,
                    code_hash=make_password(code),
                    expires_at=timezone.now() + timedelta(minutes=CODE_MINUTES),
                )
            send_password_reset_code(user, code, CODE_MINUTES)
        return Response({'message': GENERIC_SENT})


class ResetPasswordView(views.APIView):
    """POST /auth/password/reset {email, token, password, password_confirmation}"""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = 'password_reset'

    def post(self, request):
        email = str(request.data.get('email') or '').strip()
        code = str(request.data.get('token') or request.data.get('code') or '').strip()
        password = request.data.get('password') or ''
        confirmation = request.data.get('password_confirmation') or ''

        user = User.objects.filter(email__iexact=email, is_active=True).first() if email else None
        entry = None
        if user:
            entry = (PasswordResetCode.objects
                     .filter(user=user, used_at__isnull=True, expires_at__gt=timezone.now())
                     .order_by('-created_at').first())
        if not entry or entry.failed_attempts >= MAX_CODE_ATTEMPTS:
            return _error(BAD_CODE)
        if not code or not check_password(code, entry.code_hash):
            entry.failed_attempts += 1
            if entry.failed_attempts >= MAX_CODE_ATTEMPTS:
                entry.used_at = timezone.now()
            entry.save(update_fields=['failed_attempts', 'used_at'])
            return _error(BAD_CODE)

        problem = _password_problems(password, confirmation, user)
        if problem:
            return _error(problem)

        with transaction.atomic():
            user.set_password(password)
            user.save(update_fields=['password'])
            entry.used_at = timezone.now()
            entry.save(update_fields=['used_at'])
            # Signing in again is required everywhere once the password changes
            Token.objects.filter(user=user).delete()
        return Response({'message': "Your password has been reset. Sign in with your new password."})


class ChangePasswordView(views.APIView):
    """POST /auth/password/change {current_password, password, password_confirmation}"""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        user = request.user
        current = request.data.get('current_password') or ''
        password = request.data.get('password') or ''
        confirmation = request.data.get('password_confirmation') or ''
        if not user.check_password(current):
            return _error("Your current password is not correct.")
        if current == password:
            return _error("Choose a password different from your current one.")
        problem = _password_problems(password, confirmation, user)
        if problem:
            return _error(problem)
        user.set_password(password)
        user.save(update_fields=['password'])
        # Other signed-in devices are signed out; this session keeps its token
        Token.objects.filter(user=user).exclude(key=request.auth.key if request.auth else None).delete()
        return Response({'message': "Your password has been changed."})


PROFILE_TEXT_FIELDS = ('bio', 'location', 'organisation', 'job_title', 'country', 'state', 'city')
PROFILE_URL_FIELDS = ('linkedin_url', 'twitter_url', 'website_url')


class ProfileView(views.APIView):
    """PUT or PATCH /auth/profile: the learner's own name, contact details, public profile and links."""
    permission_classes = [permissions.IsAuthenticated]

    def put(self, request):
        return self._update(request)

    def patch(self, request):
        return self._update(request)

    def _update(self, request):
        user = request.user
        data = request.data
        profile, _ = Profile.objects.get_or_create(user=user)
        errors = {}

        if 'name' in data and not ('first_name' in data or 'last_name' in data):
            parts = str(data.get('name') or '').strip().split(' ', 1)
            user.first_name, user.last_name = parts[0], (parts[1] if len(parts) > 1 else '')
        for field in ('first_name', 'last_name'):
            if field in data:
                setattr(user, field, str(data.get(field) or '').strip()[:150])
        if 'phone' in data:
            user.phone = str(data.get('phone') or '').strip()[:20] or None
        if 'email' in data:
            email = str(data.get('email') or '').strip()
            if email.lower() != (user.email or '').lower():
                try:
                    validate_email(email)
                    if User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
                        errors['email'] = ["Another account already uses this email address."]
                    else:
                        user.email = email
                except ValidationError:
                    errors['email'] = ["Enter a valid email address."]

        if 'organization' in data and 'organisation' not in data:
            data = {**data, 'organisation': data['organization']}
        for field in PROFILE_TEXT_FIELDS:
            if field in data:
                value = str(data.get(field) or '').strip()
                max_len = 5000 if field == 'bio' else 100
                if len(value) > max_len:
                    errors[field] = [f"Keep this under {max_len} characters."]
                else:
                    setattr(profile, field, value or None)
        url_ok = URLValidator(schemes=['http', 'https'])
        for field in PROFILE_URL_FIELDS:
            if field in data:
                value = str(data.get(field) or '').strip()
                if value and not value.startswith(('http://', 'https://')):
                    value = 'https://' + value
                try:
                    if value:
                        url_ok(value)
                    setattr(profile, field, value or None)
                except ValidationError:
                    errors[field] = ["Enter a full web address."]

        if errors:
            first = next(iter(errors.values()))[0]
            return Response({'message': first, 'errors': errors}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        user.save()
        profile.save()
        return Response(UserSerializer(user).data)


class PublicVerificationView(views.APIView):
    """PATCH /me/profile/public-verification {is_publicly_verifiable}"""
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request):
        value = request.data.get('is_publicly_verifiable')
        if not isinstance(value, bool):
            return _error("Send is_publicly_verifiable as true or false.", status.HTTP_400_BAD_REQUEST)
        profile, _ = Profile.objects.get_or_create(user=request.user)
        profile.is_publicly_verifiable = value
        profile.save(update_fields=['is_publicly_verifiable'])
        return Response({'is_publicly_verifiable': value})
