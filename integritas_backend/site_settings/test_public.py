from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from authentication.models import User
from site_settings.models import Donation


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', EMAIL_HOST_USER='support@theintegritas.org',
                   EMAIL_HOST_PASSWORD='x', DEFAULT_FROM_EMAIL='Integritas <support@theintegritas.org>', PAYSTACK_SECRET_KEY='sk_test')
class PublicFormTests(TestCase):
    def test_contact_sends_to_support_with_reply_to(self):
        r = APIClient().post('/api/v1/site/contact', {'first_name': 'Ada', 'last_name': 'Obi', 'email': 'ada@example.com', 'type': 'Partnership', 'message': 'Hello'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['support@theintegritas.org'])
        self.assertEqual(mail.outbox[0].reply_to, ['ada@example.com'])

    def test_contact_validates(self):
        self.assertEqual(APIClient().post('/api/v1/site/contact', {'first_name': 'A', 'email': 'bad', 'message': 'x'}, format='json').status_code, 400)

    def test_donation_flow(self):
        init = mock.Mock(status_code=200); init.json.return_value = {'status': True, 'data': {'authorization_url': 'https://checkout.paystack.com/x'}}
        with mock.patch('site_settings.public.requests.post', return_value=init) as p:
            r = APIClient().post('/api/v1/site/donations', {'amount': 5000, 'name': 'Ada Obi', 'email': 'ada@example.com'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(p.call_args.kwargs['json']['amount'], 500000)
        ref = r.json()['reference']
        ver = mock.Mock(); ver.json.return_value = {'data': {'status': 'success', 'amount': 500000}}
        with mock.patch('site_settings.public.requests.get', return_value=ver):
            v = APIClient().get(f'/api/v1/site/donations/{ref}').json()
        self.assertEqual(v['status'], 'success')
        self.assertEqual(Donation.objects.get(reference=ref).status, 'success')
        admin = User.objects.create_user('adm', 'adm@example.com', 'Pass12345!', role='admin')
        c = APIClient(); c.force_authenticate(admin)
        kinds = [x['kind'] for x in c.get('/api/v1/admin/records/payments').json()['data']]
        self.assertIn('donation', kinds)

    def test_donation_minimum(self):
        self.assertEqual(APIClient().post('/api/v1/site/donations', {'amount': 50, 'name': 'A', 'email': 'a@example.com'}, format='json').status_code, 400)
