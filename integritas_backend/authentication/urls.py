from django.urls import path
from .views import (
    LoginView, RegisterView, MeView, LogoutView,
    ResendEmailVerificationView, EmailVerifyView
)
from .account_views import ForgotPasswordView, ResetPasswordView, ChangePasswordView, ProfileView

urlpatterns = [
    path('login', LoginView.as_view(), name='login'),
    path('register', RegisterView.as_view(), name='register'),
    path('me', MeView.as_view(), name='me'),
    path('logout', LogoutView.as_view(), name='logout'),
    path('profile', ProfileView.as_view(), name='profile'),

    # Passwords
    path('password/forgot', ForgotPasswordView.as_view(), name='password_forgot'),
    path('password/reset', ResetPasswordView.as_view(), name='password_reset'),
    path('password/change', ChangePasswordView.as_view(), name='password_change'),
    
    # Email Verification
    path('email/verify/resend', ResendEmailVerificationView.as_view(), name='email_verify_resend'),
    path('email/verify/<str:user_id>/<str:token_hash>', EmailVerifyView.as_view(), name='email_verify'),
]
