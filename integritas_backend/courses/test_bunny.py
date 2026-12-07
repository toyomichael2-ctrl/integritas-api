import hashlib
import re
from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from authentication.models import User
from courses import bunny
from courses.models import Course, Lesson, Module
from enrollments.models import Enrollment

VID = '11111111-2222-3333-4444-555555555555'
EMBED = f'https://player.mediadelivery.net/embed/123/{VID}'


@override_settings(BUNNY_LIBRARY_ID='123', BUNNY_API_KEY='apikey', BUNNY_TOKEN_KEY='tokenkey')
class BunnyTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('adm', 'adm@example.com', 'Pass12345!', role='admin')
        self.ben = User.objects.create_user('ben', 'ben@example.com', 'Pass12345!', role='learner')
        self.course = Course.objects.create(title='C', slug='c', status='published', price=0)
        m = Module.objects.create(course=self.course, title='M', status='published')
        self.lesson = Lesson.objects.create(module=m, title='L', status='published', video_url=EMBED)

    def client_for(self, u):
        c = APIClient(); c.force_authenticate(u); return c

    def test_signed_embed_has_valid_token(self):
        url = bunny.signed(EMBED)
        exp = re.search(r'expires=(\d+)', url).group(1)
        tok = re.search(r'token=([0-9a-f]{64})', url).group(1)
        self.assertEqual(tok, hashlib.sha256(f'tokenkey{VID}{exp}'.encode()).hexdigest())
        self.assertTrue(url.startswith(EMBED + '?'))

    def test_other_urls_unchanged(self):
        u = 'https://res.cloudinary.com/x/video/upload/v1/a.mp4'
        self.assertEqual(bunny.signed(u), u)

    def test_upload_ticket_signature(self):
        t = bunny.upload_ticket(VID)
        self.assertEqual(t['signature'], hashlib.sha256(f"123apikey{t['expires']}{VID}".encode()).hexdigest())
        self.assertEqual(t['embed_url'], EMBED)

    def test_upload_endpoint_admin_only(self):
        self.assertEqual(self.client_for(self.ben).post('/api/v1/admin/media/bunny', {'title': 'x'}).status_code, 403)
        with mock.patch('courses.bunny.create_video', return_value=VID):
            r = self.client_for(self.admin).post('/api/v1/admin/media/bunny', {'title': 'x'}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertNotIn('apikey', r.content.decode())
        self.assertEqual(r.json()['video_id'], VID)

    def test_learner_gets_signed_url_only_when_enrolled(self):
        c = self.client_for(self.ben)
        self.assertEqual(c.get(f'/api/v1/learner/lessons/{self.lesson.id}/video/playback-url').status_code, 403)
        Enrollment.objects.create(user=self.ben, course=self.course, status='active')
        r = c.get(f'/api/v1/learner/lessons/{self.lesson.id}/video/playback-url').json()
        self.assertIn('token=', r['url'])
        d = c.get(f'/api/v1/learner/lessons/{self.lesson.id}').json()
        self.assertIn('token=', d['video_url'])

    def test_public_catalogue_hides_video(self):
        r = APIClient().get('/api/v1/catalogue/courses').content.decode()
        self.assertNotIn(VID, r)
