from django.contrib import admin

from .models import Certificate


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    list_display = ('uuid', 'learner_name', 'course_title', 'status', 'issued_at', 'amount_paid')
    list_filter = ('status', 'course')
    search_fields = ('uuid', 'learner_name', 'user__email', 'payment_reference')
    readonly_fields = ('uuid', 'created_at', 'paid_at', 'payment_reference', 'amount_paid')
