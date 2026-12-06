"""Checks for the admin records: access, accounts, payments, students and progress."""
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from authentication.models import User
from certificates.models import Certificate
from courses.models import Course, Lesson, Module, ProjectSubmission
from enrollments.models import Enrollment, Transaction
from quizzes.models import Attempt, Question, Quiz

API = '/api/v1/admin/records'


class RecordsChecks(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('boss', 'boss@example.org', 'x-long-pass-1', role='admin')
        self.support = User.objects.create_user('sue', 'sue@example.org', 'x-long-pass-1', role='support')
        self.ada = User.objects.create_user('ada', 'ada@example.org', 'x-long-pass-1', first_name='Ada', last_name='Obi')
        self.ben = User.objects.create_user('ben', 'ben@example.org', 'x-long-pass-1')
        self.course = Course.objects.create(title='Foundations', track='foundational', status='published',
                                            price=Decimal('5000'), project_brief='Write a memo.')
        m = Module.objects.create(course=self.course, title='Module One', status='published')
        self.l1 = Lesson.objects.create(module=m, title='Lesson One', status='published', order=1)
        self.l2 = Lesson.objects.create(module=m, title='Lesson Two', status='published', order=2)
        Lesson.objects.create(module=m, title='Draft', status='draft', order=3)
        self.l3 = Lesson.objects.create(module=m, title='No Questions', status='published', order=4)
        for l in (self.l1, self.l2):
            q = Quiz.objects.create(lesson=l, passing_score=50)
            Question.objects.create(quiz=q, text='Q', points=1)
        Quiz.objects.create(lesson=self.l3)
        Enrollment.objects.create(user=self.ada, course=self.course, status='active')
        now = timezone.now()
        Attempt.objects.create(user=self.ada, quiz=self.l1.quiz, score=40, passed=False, submitted_at=now)
        Attempt.objects.create(user=self.ada, quiz=self.l1.quiz, score=80, passed=True, submitted_at=now)
        Attempt.objects.create(user=self.ada, quiz=self.l2.quiz, score=90, passed=True, submitted_at=None)  # not submitted
        Transaction.objects.create(user=self.ada, course=self.course, reference='T1', payment_method='card',
                                   status='success', amount=Decimal('5000'))
        Transaction.objects.create(user=self.ben, course=self.course, reference='T2', payment_method='card',
                                   status='failed', amount=Decimal('5000'))
        Certificate.objects.create(user=self.ada, course=self.course, status='issued', fee=Decimal('10000'),
                                   payment_reference='C1', amount_paid=Decimal('10000'), paid_at=now)

    def client_for(self, user=None):
        c = APIClient()
        if user:
            c.credentials(HTTP_AUTHORIZATION='Bearer ' + Token.objects.get_or_create(user=user)[0].key)
        return c

    def test_only_admins_can_read(self):
        for path in ('/summary', '/accounts', '/payments', '/students', f'/students/{self.ada.id}'):
            self.assertEqual(self.client_for().get(API + path).status_code, 401, path)
            self.assertEqual(self.client_for(self.ada).get(API + path).status_code, 403, path)
            self.assertEqual(self.client_for(self.support).get(API + path).status_code, 403, path)
            self.assertEqual(self.client_for(self.admin).get(API + path).status_code, 200, path)

    def test_accounts_list_everyone_without_private_fields(self):
        r = self.client_for(self.admin).get(API + '/accounts').json()['data']
        self.assertEqual({a['email'] for a in r}, {'boss@example.org', 'sue@example.org', 'ada@example.org', 'ben@example.org'})
        ada = next(a for a in r if a['email'] == 'ada@example.org')
        self.assertEqual(ada['name'], 'Ada Obi')
        self.assertEqual(ada['enrolments'], 1)
        self.assertNotIn('password', ada)

    def test_payments_include_enrolment_and_certificate_fees(self):
        r = self.client_for(self.admin).get(API + '/payments').json()['data']
        refs = {(p['kind'], p['reference'], p['status']) for p in r}
        self.assertEqual(refs, {('enrolment', 'T1', 'success'), ('enrolment', 'T2', 'failed'), ('certificate', 'C1', 'success')})
        s = self.client_for(self.admin).get(API + '/summary').json()
        self.assertEqual(s['payments']['enrolment_total'], '5000.00')
        self.assertEqual(s['payments']['certificate_total'], '10000.00')
        self.assertEqual(s['payments']['failed_count'], 1)
        self.assertEqual(s['accounts'], 4)
        self.assertEqual(s['students'], 1)

    def test_progress_counts_only_published_assessed_submitted(self):
        r = self.client_for(self.admin).get(API + '/students').json()['data']
        self.assertEqual(len(r), 1)
        c = r[0]['courses'][0]
        self.assertEqual(c['lessons'], 3)            # draft left out
        self.assertEqual(c['assessed_lessons'], 2)   # lesson without questions left out
        self.assertEqual(c['assessments_passed'], 1) # unsubmitted attempt does not count
        self.assertEqual(c['percent'], 50)
        self.assertFalse(c['complete'])
        self.assertEqual(c['certificate'], 'issued')

    def test_student_detail_lesson_by_lesson(self):
        d = self.client_for(self.admin).get(API + f'/students/{self.ada.id}').json()
        lessons = d['courses'][0]['modules'][0]['lessons']
        one = next(l for l in lessons if l['title'] == 'Lesson One')
        self.assertEqual((one['attempts'], one['best_score'], one['passed']), (2, 80, True))
        two = next(l for l in lessons if l['title'] == 'Lesson Two')
        self.assertEqual((two['attempts'], two['passed']), (0, False))
        self.assertEqual({p['reference'] for p in d['payments']}, {'T1', 'C1'})

    def test_complete_needs_project_passed(self):
        Attempt.objects.create(user=self.ada, quiz=self.l2.quiz, score=70, passed=True, submitted_at=timezone.now())
        c = self.client_for(self.admin).get(API + '/students').json()['data'][0]['courses'][0]
        self.assertEqual(c['percent'], 100)
        self.assertFalse(c['complete'])
        ProjectSubmission.objects.create(user=self.ada, course=self.course, status='passed', score_percent=75)
        c = self.client_for(self.admin).get(API + '/students').json()['data'][0]['courses'][0]
        self.assertTrue(c['complete'])


    def test_learner_progress_matches_records(self):
        c = self.client_for(self.ada)
        p = c.get(f'/api/v1/learner/courses/{self.course.slug}/progress').json()
        self.assertEqual((p['progress_percent'], p['lessons_completed'], p['total_lessons'], p['complete']), (50, 1, 2, False))
        e = c.get('/api/v1/me/enrolments').json()[0]
        self.assertEqual((e['progress_percent'], e['complete']), (50, False))


    def test_admin_can_set_project_brief(self):
        c = self.client_for(self.admin)
        r = c.patch(f'/api/v1/admin/courses/{self.course.id}', {'project_brief': 'New brief'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.course.refresh_from_db()
        self.assertEqual(self.course.project_brief, 'New brief')


    def test_pending_certificate_fee_counts_as_incomplete(self):
        Certificate.objects.create(user=self.ben, course=self.course, status='awaiting_payment', fee=Decimal('10000'), payment_reference='C2')
        s = self.client_for(self.admin).get(API + '/summary').json()
        self.assertEqual(s['payments']['pending_count'], 1)
