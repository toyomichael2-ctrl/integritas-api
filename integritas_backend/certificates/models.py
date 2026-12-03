import uuid

from django.conf import settings
from django.db import models

from courses.models import Course


class Certificate(models.Model):
    """A learner's certificate for one completed course. The holder's name and the course title are
    copied in when the certificate is issued, so later edits to either do not change an issued one."""
    STATUS_CHOICES = (
        ('awaiting_payment', 'Awaiting Payment'),
        ('issued', 'Issued'),
        ('revoked', 'Revoked'),
    )
    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='certificates')
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name='certificates')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='awaiting_payment')

    learner_name = models.CharField(max_length=255, blank=True)
    course_title = models.CharField(max_length=255, blank=True)

    fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    currency = models.CharField(max_length=10, default='NGN')
    payment_reference = models.CharField(max_length=100, blank=True, null=True, unique=True)
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('user', 'course')
        ordering = ['-created_at']

    def __str__(self):
        return f"Certificate {self.uuid} for {self.user} in {self.course} ({self.status})"
