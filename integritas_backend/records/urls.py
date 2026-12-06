from django.urls import path

from .views import AccountsView, PaymentsView, StudentDetailView, StudentsView, SummaryView

urlpatterns = [
    path('summary', SummaryView.as_view(), name='records_summary'),
    path('accounts', AccountsView.as_view(), name='records_accounts'),
    path('payments', PaymentsView.as_view(), name='records_payments'),
    path('students', StudentsView.as_view(), name='records_students'),
    path('students/<int:user_id>', StudentDetailView.as_view(), name='records_student'),
]
