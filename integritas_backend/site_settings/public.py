"""Public forms on the site: contact messages and donations."""
import uuid
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework import permissions, status, views
from rest_framework.response import Response

from .models import Donation

CONTACT_TO = 'support@theintegritas.org'
MIN_DONATION = Decimal('100')


def _clean(v, n=2000):
    return str(v or '').strip()[:n]


def _email_ok(e):
    try:
        validate_email(e)
        return True
    except ValidationError:
        return False


class ContactView(views.APIView):
    """POST /site/contact {first_name, last_name, email, organization?, type, message}: emailed to the support inbox."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = 'contact'

    def post(self, request):
        d = request.data
        first, last, email = _clean(d.get('first_name'), 100), _clean(d.get('last_name'), 100), _clean(d.get('email'), 200)
        org, kind, message = _clean(d.get('organization'), 200), _clean(d.get('type'), 100), _clean(d.get('message'), 5000)
        if not first or not email or not message:
            return Response({'message': 'Enter your name, email address and message.'}, status=status.HTTP_400_BAD_REQUEST)
        if not _email_ok(email):
            return Response({'message': 'Enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
        from authentication.emails import email_configured
        if not email_configured():
            return Response({'message': 'Messages cannot be sent just now. Please call or email us directly.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        name = f'{first} {last}'.strip()
        body = '\n'.join([f'Name: {name}', f'Email: {email}', f'Organization: {org or "-"}', f'Inquiry type: {kind or "-"}', '', message])
        try:
            EmailMessage(subject=f'Integritas website: {kind or "Message"} from {name}', body=body,
                         from_email=settings.DEFAULT_FROM_EMAIL, to=[getattr(settings, 'CONTACT_EMAIL', CONTACT_TO)],
                         reply_to=[email]).send(fail_silently=False)
        except Exception:
            return Response({'message': 'Your message could not be sent. Please try again in a few minutes.'},
                            status=status.HTTP_502_BAD_GATEWAY)
        return Response({'message': 'Thank you. Your message has been sent and we will reply by email.'})


def _paystack_key():
    return getattr(settings, 'PAYSTACK_SECRET_KEY', None)


def confirm_donation(donation):
    """Ask Paystack about a donation and record the result."""
    key = _paystack_key()
    if not key or donation.status == 'success':
        return donation.status
    try:
        r = requests.get(f'https://api.paystack.co/transaction/verify/{donation.reference}',
                         headers={'Authorization': f'Bearer {key}'}, timeout=15)
        data = r.json().get('data') or {}
    except Exception:
        return donation.status
    state = data.get('status')
    paid = Decimal(str(data.get('amount') or 0)) / 100
    if state == 'success' and paid >= donation.amount:
        donation.status, donation.paid_at = 'success', timezone.now()
        donation.save(update_fields=['status', 'paid_at'])
    elif state in ('failed', 'abandoned', 'reversed'):
        donation.status = 'failed'
        donation.save(update_fields=['status'])
    return donation.status


class DonationStartView(views.APIView):
    """POST /site/donations {amount, name, email, organization?, note?}: returns the Paystack checkout address."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_scope = 'contact'

    def post(self, request):
        d = request.data
        name, email = _clean(d.get('name'), 200), _clean(d.get('email'), 200)
        try:
            amount = Decimal(str(d.get('amount') or '0')).quantize(Decimal('1'))
        except (InvalidOperation, ValueError):
            amount = Decimal('0')
        if not name or not _email_ok(email):
            return Response({'message': 'Enter your full name and a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
        if amount < MIN_DONATION:
            return Response({'message': f'The smallest gift is ₦{MIN_DONATION:,.0f}.'}, status=status.HTTP_400_BAD_REQUEST)
        key = _paystack_key()
        if not key:
            return Response({'message': 'Payments are not available just now. Please try again later.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        reference = f'GIFT-{uuid.uuid4().hex[:12].upper()}'
        try:
            res = requests.post('https://api.paystack.co/transaction/initialize', json={
                'email': email, 'amount': int(amount * 100), 'reference': reference,
                'callback_url': 'https://www.theintegritas.org/donate?reference=' + reference,
                'metadata': {'purpose': 'donation', 'name': name},
            }, headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'}, timeout=15)
            body = res.json()
        except Exception:
            return Response({'message': 'Paystack could not be reached. Please try again.'}, status=status.HTTP_502_BAD_GATEWAY)
        if res.status_code != 200 or body.get('status') is not True:
            return Response({'message': f"Paystack: {body.get('message', 'the payment could not be started')}."},
                            status=status.HTTP_400_BAD_REQUEST)
        Donation.objects.create(reference=reference, name=name, email=email, amount=amount,
                                organization=_clean(d.get('organization'), 200), note=_clean(d.get('note'), 2000))
        return Response({'authorization_url': body['data']['authorization_url'], 'reference': reference})


class DonationVerifyView(views.APIView):
    """GET /site/donations/{reference}: the donation's state, confirmed with Paystack."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, reference):
        donation = Donation.objects.filter(reference=reference).first()
        if not donation:
            return Response({'message': 'Donation not found.'}, status=status.HTTP_404_NOT_FOUND)
        state = confirm_donation(donation)
        return Response({'status': state, 'amount': str(donation.amount), 'currency': donation.currency, 'name': donation.name.split(' ')[0]})
