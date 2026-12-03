"""When a certificate is earned, and how its fee is confirmed with Paystack."""
import logging
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from courses.models import Lesson, ProjectSubmission
from enrollments.models import Enrollment
from quizzes.models import Quiz

from .models import Certificate

log = logging.getLogger(__name__)


def certificate_fee():
    """The fee in naira, set on the server as CERTIFICATE_FEE (default 10000). 0 means free."""
    try:
        return Decimal(str(getattr(settings, 'CERTIFICATE_FEE', '10000')))
    except Exception:
        return Decimal('10000')


def completion(user, course):
    """Whether the learner has completed the course, with the reason when not.

    Completed means: an active enrolment; every published lesson that has an assessment passed; and,
    when the course sets a project brief, the project graded Passed. A course with neither
    assessments nor a project cannot be completed, so no certificate is issued for watching alone."""
    if not Enrollment.objects.filter(user=user, course=course, status='active').exists():
        return False, 'Not enrolled.'
    lessons = Lesson.objects.filter(module__course=course, status='published')
    if not lessons.exists():
        return False, 'The course has no published lessons.'
    assessed = Quiz.objects.filter(lesson__in=lessons, questions__isnull=False).distinct()
    total = assessed.count()
    passed = assessed.filter(attempt__user=user, attempt__passed=True).distinct().count()
    if passed < total:
        return False, f'{passed} of {total} assessments passed.'
    has_project = bool((course.project_brief or '').strip())
    if has_project and not ProjectSubmission.objects.filter(user=user, course=course, status='passed').exists():
        return False, 'The course project has not been graded Passed.'
    if total == 0 and not has_project:
        return False, 'The course has no assessments yet.'
    return True, ''


def holder_name(user):
    return f"{user.first_name} {user.last_name}".strip() or user.username


def issue(cert, amount_paid=None, reference=None):
    """Mark a certificate issued and tell the learner."""
    from authentication.models import Notification
    with transaction.atomic():
        cert = Certificate.objects.select_for_update().get(pk=cert.pk)
        if cert.status == 'issued':
            return cert
        cert.status = 'issued'
        cert.issued_at = timezone.now()
        cert.learner_name = holder_name(cert.user)
        cert.course_title = cert.course.title
        if amount_paid is not None:
            cert.amount_paid = amount_paid
            cert.paid_at = timezone.now()
        if reference:
            cert.payment_reference = reference
        cert.save()
        Notification.objects.create(
            user=cert.user,
            title='Your Certificate Is Ready',
            message=f'Your certificate for {cert.course_title} has been issued. Certificate ID: {cert.uuid}.',
        )
    return cert


def sync_for(user):
    """Create a certificate for every course the learner has completed and does not yet hold one for.
    Free certificates are issued at once; others wait for the fee."""
    fee = certificate_fee()
    held = set(Certificate.objects.filter(user=user).values_list('course_id', flat=True))
    for enrolment in Enrollment.objects.filter(user=user, status='active').select_related('course'):
        course = enrolment.course
        if course.id in held:
            continue
        done, _ = completion(user, course)
        if not done:
            continue
        cert, created = Certificate.objects.get_or_create(
            user=user, course=course,
            defaults={'fee': fee, 'currency': 'NGN', 'learner_name': holder_name(user), 'course_title': course.title},
        )
        if created and fee <= 0:
            issue(cert)


def confirm_payment(cert):
    """Ask Paystack about the certificate's pending payment and issue it when paid in full.
    Returns 'issued', 'pending', 'failed' or 'unavailable'."""
    if cert.status == 'issued':
        return 'issued'
    key = getattr(settings, 'PAYSTACK_SECRET_KEY', None)
    if not key or not cert.payment_reference:
        return 'unavailable'
    try:
        res = requests.get(
            f"https://api.paystack.co/transaction/verify/{cert.payment_reference}",
            headers={"Authorization": f"Bearer {key}"}, timeout=15,
        )
        body = res.json()
    except Exception:
        log.exception("Paystack verification failed for certificate %s", cert.uuid)
        return 'unavailable'
    if res.status_code != 200 or body.get('status') is not True:
        return 'pending'
    data = body.get('data') or {}
    state = data.get('status')
    if state == 'success':
        paid = Decimal(str(data.get('amount') or 0)) / 100
        if paid >= cert.fee and str(data.get('currency') or 'NGN').upper() == 'NGN':
            issue(cert, amount_paid=paid, reference=cert.payment_reference)
            return 'issued'
        log.warning("Certificate %s: paid %s, fee %s", cert.uuid, paid, cert.fee)
        return 'failed'
    if state in ('failed', 'abandoned', 'reversed'):
        return 'failed'
    return 'pending'
