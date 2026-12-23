"""Client onboarding wizard: step completion, mandatory POC, optional Identity & KYC / Banking,
business-type tags."""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from client import onboarding
from client.models import POC, Company, CompanyTag

LOCMEM_CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
POC_MESSAGE = 'Add at least one point of contact.'


@override_settings(CACHES=LOCMEM_CACHE)
class OnboardingWizardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = Account.objects.create_superuser(username='onboarder', email='onboarder@example.com', password='x')
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def create_client(self, **extra):
        resp = self.api.post('/api/client/', {'company_name': 'Acme Technologies', 'country': 'India', **extra}, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        return resp.data

    def patch(self, client_id, **data):
        return self.api.patch(f'/api/client/{client_id}/', data, format='json')

    def add_poc(self, client_id):
        return POC.objects.create(company_id=client_id, first_name='Asha', last_name='Rao')

    # ---- step completion
    def test_new_client_has_no_completed_steps(self):
        data = self.create_client()
        self.assertEqual(data['completed_onboarding_steps'], [])

    def test_basic_needs_a_poc(self):
        client_id = self.create_client()['id']
        resp = self.patch(client_id, completed_onboarding_steps=['basic'])
        self.assertEqual(resp.status_code, 400)
        self.assertIn(POC_MESSAGE, str(resp.data))
        self.assertEqual(Company.objects.get(pk=client_id).completed_onboarding_steps, [])

        self.add_poc(client_id)
        resp = self.patch(client_id, completed_onboarding_steps=['basic'])
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['completed_onboarding_steps'], ['basic'])

    def test_steps_accumulate_in_order_and_survive_draft_saves(self):
        client_id = self.create_client()['id']
        self.add_poc(client_id)
        self.assertEqual(self.patch(client_id, completed_onboarding_steps=['basic']).status_code, 200)
        resp = self.patch(client_id, completed_onboarding_steps=['identity', 'basic'])
        self.assertEqual(resp.data['completed_onboarding_steps'], ['basic', 'identity'])
        # Save draft: other fields change, the finished steps stay as they were.
        resp = self.patch(client_id, city='Hyderabad')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['completed_onboarding_steps'], ['basic', 'identity'])
        self.assertEqual(self.api.get(f'/api/client/{client_id}/').data['completed_onboarding_steps'], ['basic', 'identity'])

    def test_unknown_step_rejected(self):
        client_id = self.create_client()['id']
        resp = self.patch(client_id, completed_onboarding_steps=['review'])
        self.assertEqual(resp.status_code, 400)
        self.assertIn('completed_onboarding_steps', resp.data.get('errors', resp.data))

    # ---- optional Identity & KYC and Banking
    def test_identity_and_banking_can_be_left_empty(self):
        client_id = self.create_client()['id']
        self.add_poc(client_id)
        resp = self.patch(client_id, completed_onboarding_steps=['basic', 'identity'], pan='', gstin='',
                          registration_no='', authorised_signatory_name='', authorised_signatory_role='')
        self.assertEqual(resp.status_code, 200, resp.data)
        resp = self.patch(client_id, completed_onboarding_steps=['basic', 'identity', 'address', 'banking'],
                          bank_account_holder_name='', bank_name='', bank_ifsc_code='', bank_branch='')
        self.assertEqual(resp.status_code, 200, resp.data)
        company = Company.objects.get(pk=client_id)
        self.assertEqual(company.completed_onboarding_steps, ['basic', 'identity', 'address', 'banking'])
        issues = onboarding.submission_issues(company)
        self.assertFalse([i for i in issues if i['step'] in ('identity', 'banking')], issues)

    def test_identity_values_entered_are_still_checked(self):
        client_id = self.create_client()['id']
        resp = self.patch(client_id, pan='BAD')
        self.assertEqual(resp.status_code, 400)

    # ---- POC on submission
    def test_submission_requires_a_poc(self):
        client_id = self.create_client()['id']
        company = Company.objects.get(pk=client_id)
        self.assertIn('pocs', [i['field'] for i in onboarding.submission_issues(company)])
        self.add_poc(client_id)
        self.assertNotIn('pocs', [i['field'] for i in onboarding.submission_issues(company)])

    # ---- tags
    def test_business_tags_are_searchable_and_saved(self):
        names = list(CompanyTag.objects.values_list('name', flat=True))
        self.assertGreaterEqual(len(names), 85)
        search = lambda q: sorted(n for n in names if q in n.lower())  # what the Tags search box does
        self.assertEqual(search('web'), ['Web Design', 'Web Development'])
        self.assertEqual(search('chemical'), ['Chemicals'])
        self.assertIn('Banking', search('bank'))

        api_names = [t['name'] for t in self.api.get('/api/company-tags/').data]
        self.assertEqual(sorted(api_names), sorted(names))

        web = CompanyTag.objects.get(name='Web Development')
        chem = CompanyTag.objects.get(name='Chemicals')
        client_id = self.create_client(tags=[web.pk, chem.pk])['id']
        saved = self.api.get(f'/api/client/{client_id}/').data['tags']
        self.assertEqual(sorted(t['name'] for t in saved), ['Chemicals', 'Web Development'])
        self.assertEqual(CompanyTag.objects.filter(name__in=['Web Development', 'Chemicals']).count(), 2)
