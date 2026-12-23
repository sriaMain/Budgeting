"""Create / Edit Service form: Payment Type, Procurement Type (Contractor, no Freelancer),
Service Delivery Type retired, and older services keep their removed-tab data."""
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from product_group.models import Product_Services

PAYMENT_TYPES = ['one_time', 'advance', 'milestone', 'installment', 'monthly', 'quarterly', 'half_yearly', 'annual']
URL = '/api/product-services/'
LOCMEM_CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


@override_settings(CACHES=LOCMEM_CACHE)
class ServiceFormApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = Account.objects.create_superuser(username='catalog-admin', email='catalog@example.com', password='x')
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def create(self, **extra):
        return self.api.post(URL, {'product_service_name': 'Website Development', 'product_type': 'service', **extra}, format='json')

    def test_payment_type_choices(self):
        self.assertEqual([c[0] for c in Product_Services.PAYMENT_TYPE_CHOICES], PAYMENT_TYPES)
        self.assertEqual(dict(Product_Services.PAYMENT_TYPE_CHOICES)['half_yearly'], 'Half-Yearly Payment')

    def test_each_payment_type_saves_and_reads_back(self):
        for i, value in enumerate(PAYMENT_TYPES):
            with self.subTest(payment_type=value):
                resp = self.api.post(URL, {'product_service_name': f'Service {i}', 'product_type': 'service',
                                           'payment_type': value}, format='json')
                self.assertEqual(resp.status_code, 201, resp.data)
                self.assertEqual(resp.data['payment_type'], value)
                detail = self.api.get(f"{URL}{resp.data['id']}/")
                self.assertEqual(detail.data['payment_type'], value)

    def test_payment_type_is_optional_and_editable(self):
        resp = self.create()
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['payment_type'], '')
        upd = self.api.put(f"{URL}{resp.data['id']}/", {'payment_type': 'quarterly'}, format='json')
        self.assertEqual(upd.status_code, 200, upd.data)
        self.assertEqual(upd.data['payment_type'], 'quarterly')

    def test_unknown_payment_type_rejected(self):
        resp = self.create(payment_type='weekly')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('payment_type', resp.data)

    def test_contractor_available_and_freelancer_removed(self):
        values = [c[0] for c in Product_Services.PROCUREMENT_TYPE_CHOICES]
        self.assertIn('contractor', values)
        self.assertNotIn('freelancer', values)
        ok = self.create(procurement_type='contractor')
        self.assertEqual(ok.status_code, 201, ok.data)
        self.assertEqual(ok.data['procurement_type'], 'contractor')
        bad = self.api.post(URL, {'product_service_name': 'Other', 'product_type': 'service',
                                  'procurement_type': 'freelancer'}, format='json')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('procurement_type', bad.data)

    def test_service_delivery_type_is_read_only(self):
        resp = self.create(service_delivery_type='hourly')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(Product_Services.objects.get(pk=resp.data['id']).service_delivery_type, '')

    def test_existing_service_keeps_removed_tab_data_when_edited(self):
        old = Product_Services.objects.create(
            product_service_name='Legacy Service', product_type='service', service_delivery_type='retainer',
            procurement_type='freelancer', can_be_purchased=True, cost_price=Decimal('120.00'),
            vendor_reference='V-1', department_name='Engineering', suggested_designations=['Developer'],
            estimated_hours=Decimal('40'), default_cost_rate=Decimal('800'), delivery_team_type='internal',
            payment_terms_days=30)
        self.assertEqual(self.api.get(f'{URL}{old.pk}/').status_code, 200)
        # What the new service form sends on Save Changes (the legacy 'freelancer' shows as Contractor).
        resp = self.api.put(f'{URL}{old.pk}/', {
            'product_service_name': 'Legacy Service', 'product_type': 'service', 'payment_type': 'monthly',
            'procurement_type': 'contractor', 'default_engagement_type': '', 'default_contract_months': None,
        }, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        old.refresh_from_db()
        self.assertEqual((old.payment_type, old.procurement_type), ('monthly', 'contractor'))
        self.assertEqual(old.service_delivery_type, 'retainer')
        self.assertTrue(old.can_be_purchased)
        self.assertEqual(old.cost_price, Decimal('120.00'))
        self.assertEqual(old.vendor_reference, 'V-1')
        self.assertEqual(old.department_name, 'Engineering')
        self.assertEqual(old.suggested_designations, ['Developer'])
        self.assertEqual(old.estimated_hours, Decimal('40'))
        self.assertEqual(old.delivery_team_type, 'internal')
        self.assertEqual(old.payment_terms_days, 30)

    def test_product_purchase_fields_still_work(self):
        resp = self.api.post(URL, {'product_service_name': 'M365 Licence', 'product_type': 'digital',
                                   'can_be_purchased': True, 'cost_price': '50.00', 'payment_terms_days': 15}, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(resp.data['can_be_purchased'])
        self.assertEqual(resp.data['cost_price'], '50.00')
        self.assertEqual(resp.data['payment_terms_days'], 15)
