import uuid as uuidlib

import requests
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status, views
from rest_framework.response import Response

from enrollments.views import safe_return_url

from .logic import confirm_payment, sync_for
from .models import Certificate
from .pdf import render, verify_url


def _uuid_or_404(value):
    try:
        return uuidlib.UUID(str(value))
    except (ValueError, TypeError):
        return None


def _data(cert):
    return {
        'id': cert.id,
        'uuid': str(cert.uuid),
        'status': cert.status,
        'course': {'id': cert.course_id, 'slug': cert.course.slug, 'title': cert.course_title or cert.course.title},
        'course_title': cert.course_title or cert.course.title,
        'learner_name': cert.learner_name,
        'fee': str(cert.fee),
        'amount': str(cert.fee) if cert.status == 'awaiting_payment' else None,
        'currency': cert.currency,
        'amount_paid': str(cert.amount_paid) if cert.amount_paid is not None else None,
        'issued_at': cert.issued_at.isoformat() if cert.issued_at else None,
        'created_at': cert.created_at.isoformat(),
        'verify_url': verify_url(cert),
    }


def _own(request, value):
    key = _uuid_or_404(value)
    if not key:
        return None
    return Certificate.objects.select_related('course').filter(uuid=key, user=request.user).first()


class MyCertificatesView(views.APIView):
    """GET /learner/certificates: the learner's certificates. Completing a course creates its
    certificate here, awaiting the fee (or issued at once when the fee is 0)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        sync_for(request.user)
        certs = Certificate.objects.filter(user=request.user).exclude(status='revoked').select_related('course')
        return Response({'data': [_data(c) for c in certs]})


class MyCertificateView(views.APIView):
    """GET /learner/certificates/{uuid}. A certificate awaiting payment is checked with Paystack, so
    the page Paystack returns the learner to shows it issued as soon as the payment clears."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, uuid):
        cert = _own(request, uuid)
        if not cert:
            return Response({'message': 'Certificate not found.'}, status=status.HTTP_404_NOT_FOUND)
        if cert.status == 'awaiting_payment' and cert.payment_reference:
            confirm_payment(cert)
            cert.refresh_from_db()
        return Response(_data(cert))


class CertificatePaymentView(views.APIView):
    """POST /learner/certificates/{uuid}/initiate-payment: opens a Paystack checkout for the fee."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, uuid):
        cert = _own(request, uuid)
        if not cert:
            return Response({'message': 'Certificate not found.'}, status=status.HTTP_404_NOT_FOUND)
        if cert.status == 'issued':
            return Response({'message': 'This certificate has already been issued.', **_data(cert)})
        if cert.status != 'awaiting_payment':
            return Response({'message': 'This certificate cannot be paid for.'}, status=status.HTTP_400_BAD_REQUEST)
        # A payment already made but not yet confirmed must not be charged twice
        if cert.payment_reference and confirm_payment(cert) == 'issued':
            cert.refresh_from_db()
            return Response({'message': 'This certificate has already been issued.', **_data(cert)})

        key = getattr(settings, 'PAYSTACK_SECRET_KEY', None)
        if not key:
            return Response({'message': 'Payments are not available just now. Please try again later.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        reference = f"CERT-{uuidlib.uuid4().hex[:12].upper()}"
        origin = (request.headers.get('Origin') or '').rstrip('/')
        callback = safe_return_url(request.data.get('callback_url') or (f"{origin}/certificates/return" if origin else ''),
                                   '/certificates/return')
        if callback.startswith(('https://', 'http://')) and 'uuid=' not in callback:
            callback += ('&' if '?' in callback else '?') + f"uuid={cert.uuid}"
        try:
            res = requests.post(
                "https://api.paystack.co/transaction/initialize",
                json={
                    "email": request.user.email,
                    "amount": int(cert.fee * 100),
                    "reference": reference,
                    "callback_url": callback,
                    "metadata": {"purpose": "certificate", "certificate": str(cert.uuid), "course": cert.course.slug},
                },
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                timeout=15,
            )
            body = res.json()
        except Exception:
            return Response({'message': 'Paystack could not be reached. Please try again.'},
                            status=status.HTTP_502_BAD_GATEWAY)
        if res.status_code != 200 or body.get('status') is not True:
            return Response({'message': f"Paystack: {body.get('message', 'the payment could not be started')}."},
                            status=status.HTTP_400_BAD_REQUEST)
        cert.payment_reference = reference
        cert.save(update_fields=['payment_reference'])
        return Response({'authorization_url': body['data']['authorization_url'], 'reference': reference})


def _pdf_response(cert, inline):
    pdf = render(cert)
    resp = HttpResponse(pdf, content_type='application/pdf')
    name = f"integritas-certificate-{cert.uuid}.pdf"
    resp['Content-Disposition'] = f'{"inline" if inline else "attachment"}; filename="{name}"'
    return resp


class MyCertificatePdfView(views.APIView):
    """GET /learner/certificates/{uuid}/pdf"""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, uuid):
        cert = _own(request, uuid)
        if not cert or cert.status != 'issued':
            return Response({'message': 'Certificate not found.'}, status=status.HTTP_404_NOT_FOUND)
        return _pdf_response(cert, inline=False)


def _public(value):
    """An issued certificate whose holder allows public verification, or None."""
    key = _uuid_or_404(value)
    if not key:
        return None
    cert = Certificate.objects.select_related('course', 'user__profile').filter(uuid=key).first()
    if not cert or cert.status == 'awaiting_payment':
        return None
    profile = getattr(cert.user, 'profile', None) if hasattr(cert.user, 'profile') else None
    if profile is not None and not profile.is_publicly_verifiable:
        return None
    return cert


class VerifyCertificateView(views.APIView):
    """GET /verify/{uuid}: public check of a certificate by its ID."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, uuid):
        cert = _public(uuid)
        if not cert:
            return Response({'message': 'No certificate has this ID.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({
            'uuid': str(cert.uuid),
            'valid': cert.status == 'issued',
            'status': cert.status,
            'learner_name': cert.learner_name,
            'course_title': cert.course_title,
            'course': {'title': cert.course_title},
            'issued_at': cert.issued_at.isoformat() if cert.issued_at else None,
        })


class VerifyCertificatePdfView(views.APIView):
    """GET /verify/{uuid}/pdf: the public copy of an issued certificate."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, uuid):
        cert = _public(uuid)
        if not cert or cert.status != 'issued':
            return Response({'message': 'No certificate has this ID.'}, status=status.HTTP_404_NOT_FOUND)
        return _pdf_response(cert, inline=True)
