"""Admin records: every account, every payment, every student and each student's progress.

Read-only. Nothing here changes data."""
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework import views
from rest_framework.response import Response

from authentication.models import User
from authentication.permissions import IsAdminRole
from certificates.models import Certificate
from enrollments.models import Enrollment, Transaction

from . import progress as prog


def _name(u):
    return f"{u.first_name} {u.last_name}".strip() or u.username


def _roles(u):
    roles = [u.role] if u.role else []
    roles += [r for r in (u.roles_list or []) if r and r not in roles]
    if u.is_superuser and 'super_admin' not in roles:
        roles.append('super_admin')
    return roles


def _account(u):
    return {
        'id': u.id,
        'name': _name(u),
        'email': u.email,
        'phone': u.phone or '',
        'roles': _roles(u),
        'is_active': u.is_active,
        'date_joined': u.date_joined,
        'last_login': u.last_login,
        'enrolments': getattr(u, 'enrolment_count', None),
    }


def _money(v):
    return str(Decimal(v or 0).quantize(Decimal('0.01')))


class SummaryView(views.APIView):
    """GET /admin/records/summary"""
    permission_classes = [IsAdminRole]

    def get(self, request):
        users = User.objects.all()
        tx_ok = Transaction.objects.filter(status='success')
        certs_paid = Certificate.objects.filter(paid_at__isnull=False)
        by_role = {}
        for u in users.only('role', 'roles_list', 'is_superuser'):
            # each account counted once, under its main role
            r = (_roles(u) or ['learner'])[0]
            by_role[r] = by_role.get(r, 0) + 1
        return Response({
            'accounts': users.count(),
            'accounts_by_role': by_role,
            'students': Enrollment.objects.values('user').distinct().count(),
            'active_enrolments': Enrollment.objects.filter(status='active').count(),
            'payments': {
                'enrolment_count': tx_ok.count(),
                'enrolment_total': _money(tx_ok.aggregate(s=Sum('amount'))['s']),
                'certificate_count': certs_paid.count(),
                'certificate_total': _money(certs_paid.aggregate(s=Sum('amount_paid'))['s']),
                # enrolment payments and certificate fees started but not paid
                'pending_count': Transaction.objects.filter(status='pending').count() + Certificate.objects.filter(
                    paid_at__isnull=True, payment_reference__isnull=False).exclude(payment_reference='').count(),
                'failed_count': Transaction.objects.filter(status='failed').count(),
            },
            'certificates_issued': Certificate.objects.filter(status='issued').count(),
        })


class AccountsView(views.APIView):
    """GET /admin/records/accounts — every account, newest first."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = (User.objects.annotate(enrolment_count=Count('enrollments', distinct=True))
              .order_by('-date_joined', '-id'))
        return Response({'data': [_account(u) for u in qs]})


class PaymentsView(views.APIView):
    """GET /admin/records/payments — enrolment payments and certificate fees, newest first."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        rows = []
        for t in Transaction.objects.select_related('user', 'course').order_by('-created_at'):
            rows.append({
                'kind': 'enrolment',
                'reference': t.reference,
                'status': t.status,
                'amount': _money(t.amount),
                'currency': getattr(t.course, 'currency', 'NGN') or 'NGN',
                'method': t.get_payment_method_display(),
                'date': t.created_at,
                'user_id': t.user_id,
                'name': _name(t.user),
                'email': t.user.email,
                'course': t.course.title,
            })
        for c in (Certificate.objects.select_related('user', 'course')
                  .exclude(payment_reference__isnull=True).exclude(payment_reference='')
                  .order_by('-created_at')):
            rows.append({
                'kind': 'certificate',
                'reference': c.payment_reference,
                'status': 'success' if c.paid_at else 'pending',
                'amount': _money(c.amount_paid if c.paid_at else c.fee),
                'currency': c.currency or 'NGN',
                'method': 'Paystack',
                'date': c.paid_at or c.created_at,
                'user_id': c.user_id,
                'name': _name(c.user),
                'email': c.user.email,
                'course': c.course_title or c.course.title,
            })
        from site_settings.models import Donation
        for g in Donation.objects.order_by('-created_at'):
            rows.append({
                'kind': 'donation', 'reference': g.reference, 'status': g.status, 'amount': _money(g.amount),
                'currency': g.currency, 'method': 'Paystack', 'date': g.paid_at or g.created_at,
                'user_id': None, 'name': g.name, 'email': g.email, 'course': g.organization or '',
            })
        rows.sort(key=lambda r: r['date'], reverse=True)
        return Response({'data': rows})


class StudentsView(views.APIView):
    """GET /admin/records/students — everyone with an enrolment, with progress in each course."""
    permission_classes = [IsAdminRole]

    def get(self, request):
        enrolments = (Enrollment.objects.select_related('user', 'course')
                      .order_by('user_id', 'enrolled_at'))
        lessons_cache = {}
        students = {}
        for e in enrolments:
            if e.course_id not in lessons_cache:
                lessons_cache[e.course_id] = prog.course_lessons(e.course)
            lessons = lessons_cache[e.course_id]
            s = prog.summary(e.user, e.course, lessons=lessons)
            cert = Certificate.objects.filter(user=e.user, course=e.course).values('status').first()
            row = students.setdefault(e.user_id, {**_account(e.user), 'courses': []})
            row['courses'].append({
                'course_id': e.course_id,
                'course': e.course.title,
                'track': e.course.track,
                'enrolment_status': e.status,
                'enrolled_at': e.enrolled_at,
                'certificate': (cert or {}).get('status'),
                **s,
            })
        data = list(students.values())
        for d in data:
            acts = [c['last_activity'] for c in d['courses'] if c['last_activity']]
            d['last_activity'] = max(acts) if acts else None
        data.sort(key=lambda d: d['last_activity'] or d['date_joined'], reverse=True)
        return Response({'data': data})


class StudentDetailView(views.APIView):
    """GET /admin/records/students/<id> — one student's progress, lesson by lesson."""
    permission_classes = [IsAdminRole]

    def get(self, request, user_id):
        u = get_object_or_404(User, pk=user_id)
        courses = []
        for e in Enrollment.objects.filter(user=u).select_related('course').order_by('enrolled_at'):
            lessons = prog.course_lessons(e.course)
            results = prog.lesson_results(u, lessons)
            modules = []
            for l in lessons:
                if not modules or modules[-1]['id'] != l.module_id:
                    modules.append({'id': l.module_id, 'title': l.module.title, 'lessons': []})
                r = results.get(l.id, {})
                modules[-1]['lessons'].append({
                    'id': l.id,
                    'title': l.title,
                    'assessed': bool(l.question_count),
                    'questions': l.question_count,
                    'attempts': r.get('attempts', 0),
                    'best_score': r.get('best'),
                    'passed': bool(r.get('passes')),
                    'last_attempt': r.get('last'),
                })
            cert = Certificate.objects.filter(user=u, course=e.course).first()
            courses.append({
                'course_id': e.course_id,
                'course': e.course.title,
                'track': e.course.track,
                'enrolment_status': e.status,
                'enrolled_at': e.enrolled_at,
                'summary': prog.summary(u, e.course, lessons=lessons, results=results),
                'modules': modules,
                'certificate': None if not cert else {
                    'uuid': str(cert.uuid), 'status': cert.status,
                    'issued_at': cert.issued_at, 'paid_at': cert.paid_at,
                },
            })
        payments = [r for r in PaymentsView().get(request).data['data'] if r['user_id'] == u.id]
        return Response({'account': _account(u), 'courses': courses, 'payments': payments})
