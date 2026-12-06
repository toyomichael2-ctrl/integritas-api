from rest_framework import status, views, permissions
from rest_framework.response import Response
from django.shortcuts import get_object_or_404
import uuid
import requests
from django.conf import settings
from .models import Enrollment, Transaction, RefundRequest
from .serializers import EnrollmentSerializer, TransactionSerializer, RefundRequestSerializer
from courses.models import Course
from authentication.permissions import IsAdminRole, IsStaffRole, is_staff_member
from decimal import Decimal
from urllib.parse import urlparse

# Sites Paystack may send a payer back to after checkout
RETURN_HOSTS = {
    'theintegritas.org', 'www.theintegritas.org',
    'integritas-phi.vercel.app',
    'integritas-site.intelligensys.workers.dev',
    'localhost', '127.0.0.1',
}
DEFAULT_RETURN_ORIGIN = 'https://www.theintegritas.org'


def safe_return_url(url, path):
    """The caller's return address when it points at one of our sites; otherwise the main site."""
    try:
        parsed = urlparse(url or '')
        host = (parsed.hostname or '').lower()
        if parsed.scheme in ('https', 'http') and (host in RETURN_HOSTS or host.endswith('.theintegritas.org')):
            return url
    except ValueError:
        pass
    return f"{DEFAULT_RETURN_ORIGIN}{path}"

class InitiateEnrollmentView(views.APIView):
    def post(self, request):
        course_slug = request.data.get('course_slug')
        try:
            course = Course.objects.get(slug=course_slug)
            if course.status != 'published' and not is_staff_member(request.user):
                raise Course.DoesNotExist
        except Course.DoesNotExist:
            return Response({'message': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)

        # --- Prerequisite gate: Exemplar Series requires active Foundational enrollment ---
        if course.track == 'experta':
            has_foundational = Enrollment.objects.filter(
                user=request.user,
                course__track='foundational',
                status='active'
            ).exists()
            if not has_foundational:
                return Response(
                    {
                        'message': 'You must complete enrollment in the Foundational Course before you can access Exemplar Series courses.',
                        'error_code': 'FOUNDATIONAL_REQUIRED'
                    },
                    status=status.HTTP_403_FORBIDDEN
                )
        # ----------------------------------------------------------------------------

        existing = Enrollment.objects.filter(user=request.user, course=course).first()
        if existing and existing.status == 'active':
            return Response(EnrollmentSerializer(existing).data)
            
        reference = f"INT-{uuid.uuid4().hex[:12].upper()}"
        
        if course.price <= 0:
            enrollment, _ = Enrollment.objects.update_or_create(
                user=request.user,
                course=course,
                defaults={'status': 'active'}
            )
            return Response(EnrollmentSerializer(enrollment).data, status=status.HTTP_201_CREATED)
            
        paystack_key = getattr(settings, 'PAYSTACK_SECRET_KEY', None)
        if not paystack_key:
            return Response(
                {'message': 'Paystack payment gateway is not configured on the server. Please set PAYSTACK_SECRET_KEY.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
            
        callback_url = safe_return_url(request.data.get('callback_url'), '/enrolment/return')
            
        paystack_url = "https://api.paystack.co/transaction/initialize"
        headers = {
            "Authorization": f"Bearer {paystack_key}",
            "Content-Type": "application/json"
        }
        # Paystack amount is in kobo (price * 100)
        payload = {
            "email": request.user.email,
            "amount": int(course.price * 100),
            "reference": reference,
            "callback_url": callback_url
        }
        
        try:
            res = requests.post(paystack_url, json=payload, headers=headers, timeout=15)
            res_data = res.json()
            if res.status_code == 200 and res_data.get('status') is True:
                authorization_url = res_data['data']['authorization_url']
                
                # Save transaction locally in pending status
                Transaction.objects.create(
                    user=request.user,
                    course=course,
                    reference=reference,
                    payment_method='card',
                    amount=course.price,
                    status='pending'
                )
                return Response({
                    'authorization_url': authorization_url,
                    'reference': reference
                }, status=status.HTTP_200_OK)
            else:
                error_msg = res_data.get('message', 'Unknown Paystack error')
                return Response(
                    {'message': f'Failed to initialize Paystack transaction: {error_msg}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        except Exception as e:
            return Response(
                {'message': f'Connection to Paystack failed: {str(e)}'},
                status=status.HTTP_502_BAD_GATEWAY
            )

class VerifyEnrollmentView(views.APIView):
    def post(self, request):
        reference = request.data.get('reference')
        try:
            transaction = Transaction.objects.get(reference=reference, user=request.user)
        except Transaction.DoesNotExist:
            return Response({'message': 'Transaction not found'}, status=status.HTTP_404_NOT_FOUND)
            
        if transaction.status == 'success':
            enrollment, _ = Enrollment.objects.update_or_create(
                user=transaction.user,
                course=transaction.course,
                defaults={'status': 'active'}
            )
            return Response({
                'status': 'success',
                'enrolment': EnrollmentSerializer(enrollment).data
            }, status=status.HTTP_200_OK)
            
        paystack_key = getattr(settings, 'PAYSTACK_SECRET_KEY', None)
        if not paystack_key:
            return Response(
                {'message': 'Paystack payment gateway is not configured on the server. Please set PAYSTACK_SECRET_KEY.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
            
        paystack_url = f"https://api.paystack.co/transaction/verify/{reference}"
        headers = {
            "Authorization": f"Bearer {paystack_key}"
        }
        
        try:
            res = requests.get(paystack_url, headers=headers, timeout=15)
            res_data = res.json()
            if res.status_code == 200 and res_data.get('status') is True:
                paid = res_data['data']
                paystack_status = paid.get('status')
                # Paystack reports kobo; the payment must cover the amount this transaction was opened for
                paid_enough = (
                    Decimal(str(paid.get('amount') or 0)) >= transaction.amount * 100
                    and str(paid.get('currency') or 'NGN').upper() == 'NGN'
                )
                if paystack_status == 'success' and not paid_enough:
                    return Response({
                        'status': 'failed',
                        'message': 'The amount paid does not match this enrolment. Contact support with your payment reference.'
                    }, status=status.HTTP_400_BAD_REQUEST)
                if paystack_status == 'success':
                    transaction.status = 'success'
                    transaction.save()
                    
                    enrollment, _ = Enrollment.objects.update_or_create(
                        user=transaction.user,
                        course=transaction.course,
                        defaults={'status': 'active'}
                    )
                    return Response({
                        'status': 'success',
                        'enrolment': EnrollmentSerializer(enrollment).data
                    }, status=status.HTTP_200_OK)
                elif paystack_status in ['failed', 'abandoned']:
                    transaction.status = 'failed'
                    transaction.save()
                    return Response({
                        'status': 'failed',
                        'message': f'Payment was not completed. Status: {paystack_status}'
                    }, status=status.HTTP_400_BAD_REQUEST)
                else:
                    return Response({
                        'status': 'pending',
                        'message': 'Payment is still pending verification.'
                    }, status=status.HTTP_200_OK)
            else:
                error_msg = res_data.get('message', 'Verification failed')
                return Response(
                    {'message': f'Paystack verification error: {error_msg}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        except Exception as e:
            return Response(
                {'message': f'Connection to Paystack failed: {str(e)}'},
                status=status.HTTP_502_BAD_GATEWAY
            )

class MyEnrollmentsView(views.APIView):
    def get(self, request):
        from records.progress import summary
        enrollments = Enrollment.objects.filter(user=request.user).select_related('course')
        data = EnrollmentSerializer(enrollments, many=True).data
        for item, e in zip(data, enrollments):
            # Progress is the share of assessed lessons passed, the same measure the admin records use
            s = summary(request.user, e.course)
            item['progress_percent'] = s['percent'] or 0
            item['lessons_completed'] = s['assessments_passed']
            item['total_lessons'] = s['assessed_lessons']
            item['complete'] = s['complete']
        return Response(data)

class MyTransactionsView(views.APIView):
    def get(self, request):
        transactions = Transaction.objects.filter(user=request.user)
        return Response(TransactionSerializer(transactions, many=True).data)

class ExpertCourseEnrolView(views.APIView):
    """
    POST /learner/expert-courses/{slug}/enrol
    Immediately enrols an authenticated learner in a free expert / experta course.
    Returns the resulting enrolment object.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, course_slug):
        try:
            course = Course.objects.get(slug=course_slug, track='experta', status='published')
        except Course.DoesNotExist:
            return Response({'message': 'Course not found'}, status=status.HTTP_404_NOT_FOUND)

        # --- Prerequisite gate: Exemplar Series requires active Foundational enrollment ---
        has_foundational = Enrollment.objects.filter(
            user=request.user,
            course__track='foundational',
            status='active'
        ).exists()
        if not has_foundational:
            return Response(
                {
                    'message': 'You must complete enrollment in the Foundational Course before you can access Exemplar Series courses.',
                    'error_code': 'FOUNDATIONAL_REQUIRED'
                },
                status=status.HTTP_403_FORBIDDEN
            )
        # ----------------------------------------------------------------------------

        if course.price > 0:
            return Response(
                {'message': 'This course requires payment. Use the standard enrolment flow.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        enrollment, created = Enrollment.objects.update_or_create(
            user=request.user,
            course=course,
            defaults={'status': 'active'}
        )

        return Response(EnrollmentSerializer(enrollment).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class AdminEnrollmentsView(views.APIView):
    permission_classes = [IsStaffRole]

    def get(self, request):
        enrollments = Enrollment.objects.all()
        return Response(EnrollmentSerializer(enrollments, many=True).data)

class AdminTransactionsView(views.APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        status_filter = request.query_params.get('status')
        queryset = Transaction.objects.all().order_by('-created_at')
        
        if status_filter:
            queryset = queryset.filter(status=status_filter)
            
        per_page = int(request.query_params.get('per_page', 20))
        page = int(request.query_params.get('page', 1))
        
        total = queryset.count()
        start = (page - 1) * per_page
        end = start + per_page
        sliced = queryset[start:end]
        
        serializer = TransactionSerializer(sliced, many=True)
        data = serializer.data
        for item in data:
            item['type'] = 'Payment'
            
        return Response({
            'data': data,
            'meta': {
                'total': total,
                'page': page,
                'per_page': per_page
            }
        })

class AdminTransactionDetailView(views.APIView):
    permission_classes = [IsAdminRole]

    def get(self, request, transaction_id):
        tx = get_object_or_404(Transaction, id=transaction_id)
        data = TransactionSerializer(tx).data
        data['type'] = 'Payment'
        return Response(data)

class AdminTransactionManualRefundView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, transaction_id):
        tx = get_object_or_404(Transaction, id=transaction_id)
        
        # Update transaction status to failed
        tx.status = 'failed'
        tx.save()
        
        Enrollment.objects.filter(user=tx.user, course=tx.course).update(status='cancelled')
        
        data = TransactionSerializer(tx).data
        data['type'] = 'Payment'
        return Response(data)

class SupportTransactionFlagRefundView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, transaction_id):
        tx = get_object_or_404(Transaction, id=transaction_id)
        reason = request.data.get('reason', 'Flagged for refund')
        
        tx.status = 'refund_requested'
        tx.save()
        
        req = RefundRequest.objects.create(
            transaction=tx,
            reason=reason,
            status='pending'
        )
        
        return Response(RefundRequestSerializer(req).data, status=status.HTTP_201_CREATED)

class AdminRefundRequestsListView(views.APIView):
    permission_classes = [IsAdminRole]

    def get(self, request):
        status_filter = request.query_params.get('status')
        queryset = RefundRequest.objects.all().order_by('-created_at')
        
        if status_filter:
            queryset = queryset.filter(status=status_filter)
            
        per_page = int(request.query_params.get('per_page', 20))
        page = int(request.query_params.get('page', 1))
        
        total = queryset.count()
        start = (page - 1) * per_page
        end = start + per_page
        sliced = queryset[start:end]
        
        serializer = RefundRequestSerializer(sliced, many=True)
        return Response({
            'data': serializer.data,
            'meta': {
                'total': total,
                'page': page,
                'per_page': per_page
            }
        })

class AdminRefundRequestApproveView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, request_id):
        req = get_object_or_404(RefundRequest, id=request_id)
        notes = request.data.get('notes', '')
        
        req.status = 'approved'
        req.notes = notes
        req.save()
        
        tx = req.transaction
        tx.status = 'failed'
        tx.save()
        
        Enrollment.objects.filter(user=tx.user, course=tx.course).update(status='cancelled')
        
        return Response(RefundRequestSerializer(req).data)

class AdminRefundRequestRejectView(views.APIView):
    permission_classes = [IsAdminRole]

    def post(self, request, request_id):
        req = get_object_or_404(RefundRequest, id=request_id)
        notes = request.data.get('notes', '')
        
        req.status = 'rejected'
        req.notes = notes
        req.save()
        
        tx = req.transaction
        tx.status = 'success'
        tx.save()
        
        return Response(RefundRequestSerializer(req).data)



