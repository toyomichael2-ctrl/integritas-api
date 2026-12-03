"""End-to-end checks of access rules, accounts, assessments, payments and certificates.

Run with: python manage.py test certificates
"""
import re
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from authentication.models import Profile, User
from courses.models import Course, Lesson, Module, ProjectSubmission
from enrollments.models import Enrollment, Transaction
from quizzes.models import Option, Question, Quiz

from .models import Certificate

API = '/api/v1'
LEAKED_ADMIN_EMAIL = 'mail@fiscaltransparency.org'
LEAKED_ADMIN_PASSWORD = 'Integritas@7$'


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PAYSTACK_SECRET_KEY='sk_test_dummy',
    CERTIFICATE_FEE='10000',
)
class LaunchChecks(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser('boss', 'boss@example.org', 'Adm1n-pass-long', role='admin')
        self.learner = self._user('ada', 'ada@example.org', 'learner')
        self.other = self._user('ben', 'ben@example.org', 'learner')
        self.tutor = self._user('tutu', 'tutu@example.org', 'tutor')
        Profile.objects.filter(user=self.tutor).update(account_number='0123456789', bank_name='Bank')

        self.course = Course.objects.create(title='Foundations', track='foundational', status='published',
                                            price=Decimal('5000'), project_brief='Write a short policy memo.')
        self.module = Module.objects.create(course=self.course, title='Module One', status='draft')
        self.lesson = Lesson.objects.create(module=self.module, title='Lesson One', status='published',
                                            video_url='https://video.example/one.mp4',
                                            material_url='https://files.example/one.pdf', assigned_tutor=self.tutor)
        self.draft_lesson = Lesson.objects.create(module=self.module, title='Lesson Two', status='draft',
                                                  video_url='https://video.example/two.mp4')
        quiz = Quiz.objects.create(lesson=self.lesson, passing_score=50)
        for i in range(2):
            q = Question.objects.create(quiz=quiz, text=f'Question {i}', points=1)
            Option.objects.create(question=q, text='Right', is_correct=True)
            Option.objects.create(question=q, text='Wrong', is_correct=False)
        self.draft_course = Course.objects.create(title='Hidden Draft', track='foundational', status='draft')
        self.exemplar = Course.objects.create(title='Exemplar Class', track='experta', status='published',
                                              price=Decimal('0'), video_url='https://video.example/exemplar.mp4')

    def _user(self, username, email, role):
        u = User.objects.create_user(username, email, 'Str0ng-pass-word', role=role)
        Profile.objects.create(user=u)
        return u

    def client_for(self, user=None):
        c = APIClient()
        if user:
            c.credentials(HTTP_AUTHORIZATION=f'Bearer {Token.objects.get_or_create(user=user)[0].key}')
        return c

    # ---- the published admin password no longer works or creates an account -------------------------
    def test_leaked_admin_password_creates_nothing(self):
        r = APIClient().post(f'{API}/auth/login', {'email': LEAKED_ADMIN_EMAIL, 'password': LEAKED_ADMIN_PASSWORD}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(User.objects.filter(email=LEAKED_ADMIN_EMAIL).exists())

    def test_leaked_admin_password_does_not_reset_existing_admin(self):
        real = User.objects.create_superuser('admin_fiscal', LEAKED_ADMIN_EMAIL, 'A-new-secret-9')
        r = APIClient().post(f'{API}/auth/login', {'email': LEAKED_ADMIN_EMAIL, 'password': LEAKED_ADMIN_PASSWORD}, format='json')
        self.assertEqual(r.status_code, 400)
        real.refresh_from_db()
        self.assertTrue(real.check_password('A-new-secret-9'))

    # ---- staff endpoints are closed to learners and visitors -----------------------------------------
    def test_user_list_is_not_public(self):
        self.assertIn(APIClient().get(f'{API}/support/users').status_code, (401, 403))
        self.assertEqual(self.client_for(self.learner).get(f'{API}/support/users').status_code, 403)
        self.assertEqual(self.client_for(self.admin).get(f'{API}/support/users').status_code, 200)

    def test_learner_cannot_make_themselves_admin(self):
        c = self.client_for(self.learner)
        self.assertEqual(c.post(f'{API}/admin/staff', {'email': 'x@example.org', 'password': 'Whatever-123', 'role': 'admin'}, format='json').status_code, 403)
        self.assertEqual(c.patch(f'{API}/admin/staff/{self.learner.id}/roles', {'roles': ['admin']}, format='json').status_code, 403)
        self.assertEqual(c.post(f'{API}/admin/staff/{self.admin.id}/reset-password', {'password': 'taken-over-1'}, format='json').status_code, 403)
        self.assertEqual(c.delete(f'{API}/admin/staff/{self.admin.id}').status_code, 403)
        self.assertEqual(c.post(f'{API}/admin/foundational-tutors', {'email': 'y@example.org', 'password': 'Whatever-123'}, format='json').status_code, 403)
        self.learner.refresh_from_db()
        self.assertEqual(self.learner.role, 'learner')
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_admin_still_manages_staff_and_roles_are_checked(self):
        c = self.client_for(self.admin)
        self.assertEqual(c.post(f'{API}/admin/staff', {'email': 'sup@example.org', 'password': 'Support-pass-9', 'role': 'support'}, format='json').status_code, 201)
        self.assertEqual(c.post(f'{API}/admin/staff', {'email': 'bad@example.org', 'password': 'Support-pass-9', 'role': 'emperor'}, format='json').status_code, 400)

    def test_learner_cannot_change_courses_or_read_answers(self):
        c = self.client_for(self.learner)
        self.assertEqual(c.patch(f'{API}/lms/courses/{self.course.id}', {'price': '0'}, format='json').status_code, 403)
        self.assertEqual(c.post(f'{API}/lms/courses', {'title': 'Spam'}, format='json').status_code, 403)
        self.assertEqual(c.delete(f'{API}/lms/lessons/{self.lesson.id}').status_code, 403)
        self.assertEqual(c.post(f'{API}/lms/lessons/{self.lesson.id}/publish').status_code, 403)
        self.assertEqual(c.get(f'{API}/admin/lesson-versions/{self.lesson.id}/cbt-questions').status_code, 403)
        self.assertEqual(c.post(f'{API}/categories', {'name': 'x'}, format='json').status_code, 403)
        self.course.refresh_from_db()
        self.assertEqual(self.course.price, Decimal('5000'))

    # ---- the public catalogue --------------------------------------------------------------------------
    def test_catalogue_hides_drafts_and_paid_media(self):
        r = APIClient().get(f'{API}/catalogue/courses')
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        slugs = [c['slug'] for c in r.json()]
        self.assertNotIn(self.draft_course.slug, slugs)
        for secret in ('one.mp4', 'one.pdf', 'two.mp4', 'exemplar.mp4', 'tutu@example.org', '0123456789'):
            self.assertNotIn(secret, body)
        course = next(c for c in r.json() if c['slug'] == self.course.slug)
        lessons = [l for m in course['modules'] for l in m['lessons']]
        self.assertEqual([l['id'] for l in lessons], [self.lesson.id])
        self.assertEqual(lessons[0]['assigned_tutor']['name'], 'tutu')
        self.assertEqual(APIClient().get(f'{API}/catalogue/courses/{self.draft_course.slug}').status_code, 404)

    def test_admin_catalogue_sees_everything(self):
        r = self.client_for(self.admin).get(f'{API}/lms/courses')
        self.assertIn('one.mp4', r.content.decode())
        self.assertIn(self.draft_course.slug, [c['slug'] for c in r.json()])

    # ---- lessons need an enrolment --------------------------------------------------------------------
    def test_lesson_needs_active_enrolment(self):
        c = self.client_for(self.learner)
        self.assertEqual(c.get(f'{API}/learner/lessons/{self.lesson.id}').status_code, 403)
        self.assertEqual(c.get(f'{API}/learner/lessons/{self.lesson.slug}/video/playback-url').status_code, 403)
        self.assertEqual(c.post(f'{API}/learner/lessons/{self.lesson.id}/cbt/attempts').status_code, 403)
        Enrollment.objects.create(user=self.learner, course=self.course, status='active')
        r = c.get(f'{API}/learner/lessons/{self.lesson.id}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['video_url'], 'https://video.example/one.mp4')
        self.assertEqual(r.json()['course']['slug'], self.course.slug)
        self.assertTrue(r.json()['has_quiz'])
        self.assertNotIn('tutu@example.org', r.content.decode())
        self.assertEqual(c.get(f'{API}/learner/lessons/{self.lesson.slug}').status_code, 200)
        self.assertEqual(c.get(f'{API}/learner/lessons/{self.draft_lesson.id}').status_code, 403)

    # ---- assessments ------------------------------------------------------------------------------------
    def _pass_assessment(self, c):
        r = c.post(f'{API}/learner/lessons/{self.lesson.id}/cbt/attempts')
        self.assertEqual(r.status_code, 200)
        attempt = r.json()
        answers = [[o['text'] for o in q['options']].index('Right') for q in attempt['questions']]
        r = c.post(f"{API}/learner/cbt/attempts/{attempt['id']}/submit", {'answers': answers}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['passed'])
        return attempt['id'], answers

    def test_assessment_submits_once(self):
        Enrollment.objects.create(user=self.learner, course=self.course, status='active')
        c = self.client_for(self.learner)
        attempt_id, answers = self._pass_assessment(c)
        self.assertEqual(c.post(f'{API}/learner/cbt/attempts/{attempt_id}/submit', {'answers': answers}, format='json').status_code, 409)
        # another learner cannot submit someone else's attempt
        self.assertEqual(self.client_for(self.other).post(f'{API}/learner/cbt/attempts/{attempt_id}/submit', {'answers': answers}, format='json').status_code, 404)

    def test_lesson_without_questions_cannot_be_passed(self):
        Enrollment.objects.create(user=self.learner, course=self.course, status='active')
        empty = Lesson.objects.create(module=self.module, title='Lesson Three', status='published')
        self.assertEqual(self.client_for(self.learner).post(f'{API}/learner/lessons/{empty.id}/cbt/attempts').status_code, 404)

    # ---- tutors ------------------------------------------------------------------------------------------
    def test_tutor_edits_only_assigned_lessons(self):
        c = self.client_for(self.tutor)
        r = c.patch(f'{API}/lms/lessons/{self.lesson.id}', {'content': 'Updated notes', 'status': 'draft'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.content, 'Updated notes')
        self.assertEqual(self.lesson.status, 'published')
        self.assertEqual(c.patch(f'{API}/lms/lessons/{self.draft_lesson.id}', {'content': 'x'}, format='json').status_code, 403)
        self.assertEqual(c.get(f'{API}/admin/lesson-versions/{self.lesson.id}/cbt-questions').status_code, 200)

    # ---- enrolment payments ----------------------------------------------------------------------------
    def test_underpaid_enrolment_is_refused(self):
        Transaction.objects.create(user=self.learner, course=self.course, reference='INT-ABC', payment_method='card',
                                   amount=Decimal('5000'), status='pending')
        paid_little = FakeResponse(200, {'status': True, 'data': {'status': 'success', 'amount': 100, 'currency': 'NGN'}})
        with mock.patch('enrollments.views.requests.get', return_value=paid_little):
            r = self.client_for(self.learner).post(f'{API}/enrolment/verify', {'reference': 'INT-ABC'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Enrollment.objects.filter(user=self.learner, course=self.course, status='active').exists())
        paid_full = FakeResponse(200, {'status': True, 'data': {'status': 'success', 'amount': 500000, 'currency': 'NGN'}})
        with mock.patch('enrollments.views.requests.get', return_value=paid_full):
            self.assertEqual(self.client_for(self.other).post(f'{API}/enrolment/verify', {'reference': 'INT-ABC'}, format='json').status_code, 404)
            r = self.client_for(self.learner).post(f'{API}/enrolment/verify', {'reference': 'INT-ABC'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(Enrollment.objects.filter(user=self.learner, course=self.course, status='active').exists())

    def test_draft_course_cannot_be_bought(self):
        r = self.client_for(self.learner).post(f'{API}/enrolment/initiate', {'course_slug': self.draft_course.slug}, format='json')
        self.assertEqual(r.status_code, 404)

    # ---- certificates ------------------------------------------------------------------------------------
    def test_certificate_flow(self):
        Enrollment.objects.create(user=self.learner, course=self.course, status='active')
        c = self.client_for(self.learner)
        self.assertEqual(c.get(f'{API}/learner/certificates').json()['data'], [])
        self._pass_assessment(c)
        # assessments passed, project not yet graded: no certificate
        self.assertEqual(c.get(f'{API}/learner/certificates').json()['data'], [])
        ProjectSubmission.objects.create(course=self.course, user=self.learner, status='passed', score_percent=80)
        certs = c.get(f'{API}/learner/certificates').json()['data']
        self.assertEqual(len(certs), 1)
        cert = certs[0]
        self.assertEqual(cert['status'], 'awaiting_payment')
        self.assertEqual(Decimal(cert['amount']), Decimal('10000'))
        uuid = cert['uuid']

        # nobody else can see, pay for or download it; the public check does not show unpaid certificates
        self.assertEqual(self.client_for(self.other).get(f'{API}/learner/certificates/{uuid}').status_code, 404)
        self.assertEqual(APIClient().get(f'{API}/verify/{uuid}').status_code, 404)
        self.assertEqual(c.get(f'{API}/learner/certificates/{uuid}/pdf').status_code, 404)

        init = FakeResponse(200, {'status': True, 'data': {'authorization_url': 'https://checkout.paystack.com/x'}})
        with mock.patch('certificates.views.requests.post', return_value=init) as post:
            r = c.post(f'{API}/learner/certificates/{uuid}/initiate-payment', {}, format='json', HTTP_ORIGIN='https://integritas-site.intelligensys.workers.dev')
        self.assertEqual(r.status_code, 200)
        sent = post.call_args.kwargs['json']
        self.assertEqual(sent['amount'], 1000000)
        self.assertTrue(sent['callback_url'].startswith('https://integritas-site.intelligensys.workers.dev/certificates/return?uuid='))

        paid = FakeResponse(200, {'status': True, 'data': {'status': 'success', 'amount': 1000000, 'currency': 'NGN'}})
        with mock.patch('certificates.logic.requests.get', return_value=paid):
            r = c.get(f'{API}/learner/certificates/{uuid}')
        self.assertEqual(r.json()['status'], 'issued')
        self.assertEqual(r.json()['learner_name'], 'ada')

        pdf = c.get(f'{API}/learner/certificates/{uuid}/pdf')
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        v = APIClient().get(f'{API}/verify/{uuid}')
        self.assertEqual(v.status_code, 200)
        self.assertTrue(v.json()['valid'])
        self.assertEqual(v.json()['course_title'], 'Foundations')
        self.assertTrue(APIClient().get(f'{API}/verify/{uuid}/pdf').content.startswith(b'%PDF'))

        # holder turns public verification off
        self.assertEqual(c.patch(f'{API}/me/profile/public-verification', {'is_publicly_verifiable': False}, format='json').status_code, 200)
        self.assertEqual(APIClient().get(f'{API}/verify/{uuid}').status_code, 404)
        self.assertFalse(c.get(f'{API}/auth/me').json()['is_publicly_verifiable'])

    @override_settings(CERTIFICATE_FEE='0')
    def test_free_certificate_issued_at_once(self):
        self.course.project_brief = ''
        self.course.save()
        Enrollment.objects.create(user=self.learner, course=self.course, status='active')
        c = self.client_for(self.learner)
        self._pass_assessment(c)
        certs = c.get(f'{API}/learner/certificates').json()['data']
        self.assertEqual(certs[0]['status'], 'issued')

    # ---- passwords and profile ------------------------------------------------------------------------
    def test_password_reset_by_code(self):
        anon = APIClient()
        r = anon.post(f'{API}/auth/password/forgot', {'email': 'ada@example.org'}, format='json')
        self.assertEqual(r.status_code, 200)
        same = anon.post(f'{API}/auth/password/forgot', {'email': 'nobody@example.org'}, format='json')
        self.assertEqual(same.json()['message'], r.json()['message'])
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(r'\b(\d{6})\b', mail.outbox[0].body).group(1)
        old_token = Token.objects.get_or_create(user=self.learner)[0].key

        bad = anon.post(f'{API}/auth/password/reset', {'email': 'ada@example.org', 'token': '000000' if code != '000000' else '111111',
                                                     'password': 'Brand-new-pass-7', 'password_confirmation': 'Brand-new-pass-7'}, format='json')
        self.assertEqual(bad.status_code, 422)
        weak = anon.post(f'{API}/auth/password/reset', {'email': 'ada@example.org', 'token': code,
                                                      'password': '123', 'password_confirmation': '123'}, format='json')
        self.assertEqual(weak.status_code, 422)
        ok = anon.post(f'{API}/auth/password/reset', {'email': 'ada@example.org', 'token': code,
                                                    'password': 'Brand-new-pass-7', 'password_confirmation': 'Brand-new-pass-7'}, format='json')
        self.assertEqual(ok.status_code, 200)
        self.assertFalse(Token.objects.filter(key=old_token).exists())
        again = anon.post(f'{API}/auth/password/reset', {'email': 'ada@example.org', 'token': code,
                                                       'password': 'Other-pass-77x', 'password_confirmation': 'Other-pass-77x'}, format='json')
        self.assertEqual(again.status_code, 422)
        login = anon.post(f'{API}/auth/login', {'email': 'ada@example.org', 'password': 'Brand-new-pass-7'}, format='json')
        self.assertEqual(login.status_code, 200)

    def test_code_locks_after_five_wrong_tries(self):
        anon = APIClient()
        anon.post(f'{API}/auth/password/forgot', {'email': 'ada@example.org'}, format='json')
        code = re.search(r'\b(\d{6})\b', mail.outbox[0].body).group(1)
        wrong = '999999' if code != '999999' else '888888'
        for _ in range(5):
            anon.post(f'{API}/auth/password/reset', {'email': 'ada@example.org', 'token': wrong,
                                                   'password': 'Brand-new-pass-7', 'password_confirmation': 'Brand-new-pass-7'}, format='json')
        r = anon.post(f'{API}/auth/password/reset', {'email': 'ada@example.org', 'token': code,
                                                   'password': 'Brand-new-pass-7', 'password_confirmation': 'Brand-new-pass-7'}, format='json')
        self.assertEqual(r.status_code, 422)

    def test_change_password_and_profile(self):
        c = self.client_for(self.learner)
        self.assertEqual(c.post(f'{API}/auth/password/change', {'current_password': 'wrong', 'password': 'Newer-pass-88', 'password_confirmation': 'Newer-pass-88'}, format='json').status_code, 422)
        self.assertEqual(c.post(f'{API}/auth/password/change', {'current_password': 'Str0ng-pass-word', 'password': 'Newer-pass-88', 'password_confirmation': 'Newer-pass-88'}, format='json').status_code, 200)
        self.assertEqual(c.get(f'{API}/auth/me').status_code, 200)  # this session stays signed in
        r = c.put(f'{API}/auth/profile', {'first_name': 'Ada', 'last_name': 'Obi', 'organisation': 'CeFTPI', 'linkedin_url': 'linkedin.com/in/ada', 'email': 'ben@example.org'}, format='json')
        self.assertEqual(r.status_code, 422)  # email belongs to another account
        r = c.put(f'{API}/auth/profile', {'first_name': 'Ada', 'last_name': 'Obi', 'organisation': 'CeFTPI', 'linkedin_url': 'linkedin.com/in/ada', 'bio': 'Auditor'}, format='json')
        self.assertEqual(r.status_code, 200)
        me = c.get(f'{API}/auth/me').json()
        self.assertEqual(me['name'], 'Ada Obi')
        self.assertEqual(me['organisation'], 'CeFTPI')
        self.assertEqual(me['linkedin_url'], 'https://linkedin.com/in/ada')
        self.assertEqual(me['bio'], 'Auditor')

    def test_registration_checks_passwords(self):
        anon = APIClient()
        weak = anon.post(f'{API}/auth/register', {'name': 'New Person', 'email': 'new@example.org', 'password': 'password', 'password_confirmation': 'password'}, format='json')
        self.assertEqual(weak.status_code, 400)
        mismatch = anon.post(f'{API}/auth/register', {'name': 'New Person', 'email': 'new@example.org', 'password': 'Good-pass-123', 'password_confirmation': 'Other-pass-123'}, format='json')
        self.assertEqual(mismatch.status_code, 400)
        ok = anon.post(f'{API}/auth/register', {'name': 'New Person', 'email': 'new@example.org', 'password': 'Good-pass-123', 'password_confirmation': 'Good-pass-123'}, format='json')
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(ok.json()['role'], 'learner')
        dup = anon.post(f'{API}/auth/register', {'name': 'Dup', 'email': 'NEW@example.org', 'password': 'Good-pass-123', 'password_confirmation': 'Good-pass-123'}, format='json')
        self.assertEqual(dup.status_code, 400)
