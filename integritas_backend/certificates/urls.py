from django.urls import path

from .views import (
    CertificatePaymentView, MyCertificatePdfView, MyCertificatesView, MyCertificateView,
    VerifyCertificatePdfView, VerifyCertificateView,
)

urlpatterns = [
    path('learner/certificates', MyCertificatesView.as_view(), name='my_certificates'),
    path('learner/certificates/<str:uuid>', MyCertificateView.as_view(), name='my_certificate'),
    path('learner/certificates/<str:uuid>/initiate-payment', CertificatePaymentView.as_view(), name='certificate_payment'),
    path('learner/certificates/<str:uuid>/pdf', MyCertificatePdfView.as_view(), name='my_certificate_pdf'),
    path('verify/<str:uuid>', VerifyCertificateView.as_view(), name='verify_certificate'),
    path('verify/<str:uuid>/pdf', VerifyCertificatePdfView.as_view(), name='verify_certificate_pdf'),
]
