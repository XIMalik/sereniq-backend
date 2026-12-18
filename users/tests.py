from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase, APIClient
from rest_framework import status
from rest_framework.authtoken.models import Token

User = get_user_model()


class UserModelTest(TestCase):
    """Test User model"""

    def setUp(self):
        self.user_data = {
            'email': 'test@example.com',
            'name': 'Test User',
            'password': 'testpass123'
        }

    def test_create_user(self):
        """Test creating a user"""
        user = User.objects.create_user(**self.user_data)
        self.assertEqual(user.email, self.user_data['email'])
        self.assertTrue(user.check_password(self.user_data['password']))
        self.assertEqual(user.role, 'team_member')
        self.assertTrue(user.is_active)

    def test_create_superuser(self):
        """Test creating a superuser"""
        user = User.objects.create_superuser(
            email='admin@example.com',
            password='admin123',
            name='Admin User'
        )
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertEqual(user.role, 'admin')

    def test_user_str(self):
        """Test user string representation"""
        user = User.objects.create_user(**self.user_data)
        self.assertEqual(str(user), self.user_data['email'])


class UserAPITest(APITestCase):
    """Test User API endpoints"""

    def setUp(self):
        self.client = APIClient()
        self.register_url = '/api/users/register/'
        self.login_url = '/api/users/login/'
        self.profile_url = '/api/users/profile/'

    def test_register_user(self):
        """Test user registration"""
        data = {
            'email': 'newuser@example.com',
            'name': 'New User',
            'phone_number': '+1234567890',
            'password': 'newpass123',
            'role': 'team_member'
        }
        response = self.client.post(self.register_url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn('token', response.data)
        self.assertIn('user', response.data)
        self.assertEqual(response.data['user']['email'], data['email'])

    def test_register_user_invalid_email(self):
        """Test registration with invalid email"""
        data = {
            'email': 'invalid-email',
            'name': 'Test User',
            'password': 'testpass123'
        }
        response = self.client.post(self.register_url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_login_user(self):
        """Test user login"""
        # Create user first
        user = User.objects.create_user(
            email='test@example.com',
            name='Test User',
            password='testpass123'
        )
        
        # Login
        data = {
            'email': 'test@example.com',
            'password': 'testpass123'
        }
        response = self.client.post(self.login_url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('token', response.data)
        self.assertIn('user', response.data)

    def test_login_invalid_credentials(self):
        """Test login with invalid credentials"""
        data = {
            'email': 'wrong@example.com',
            'password': 'wrongpass'
        }
        response = self.client.post(self.login_url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_get_profile(self):
        """Test getting user profile"""
        # Create user and token
        user = User.objects.create_user(
            email='test@example.com',
            name='Test User',
            password='testpass123'
        )
        token = Token.objects.create(user=user)
        
        # Get profile
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
        response = self.client.get(self.profile_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['email'], user.email)

    def test_get_profile_unauthenticated(self):
        """Test getting profile without authentication"""
        response = self.client.get(self.profile_url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class UserPermissionsTest(APITestCase):
    """Test user permissions"""

    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            email='admin@example.com',
            name='Admin User',
            password='admin123',
            role='admin'
        )
        self.staff = User.objects.create_user(
            email='staff@example.com',
            name='Staff User',
            password='staff123',
            role='staff'
        )
        self.user = User.objects.create_user(
            email='user@example.com',
            name='Regular User',
            password='user123',
            role='team_member'
        )

    def test_admin_can_list_users(self):
        """Test admin can list all users"""
        token = Token.objects.create(user=self.admin)
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
        response = self.client.get('/api/users/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_regular_user_cannot_list_users(self):
        """Test regular user cannot list all users"""
        token = Token.objects.create(user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
        response = self.client.get('/api/users/')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class AdminGroupTests(TestCase):
    """Each admin group sees only its own models, and no group can raise its own privileges."""

    @classmethod
    def setUpTestData(cls):
        from django.core.management import call_command
        call_command('setup_groups', verbosity=0, stdout=__import__('io').StringIO())
        cls.root = User.objects.create_superuser('root@example.com', 'pw', name='Root')
        cls.customer = User.objects.create_user('c@example.com', 'pw', name='C')

    def member(self, group):
        from django.contrib.auth.models import Group
        user = User.objects.create_user(f'{len(group)}{group[:3]}@example.com', 'pw', name=group, role='team_member', is_staff=True)
        user.groups.add(Group.objects.get(name=group))
        self.client.force_login(user)
        return user

    def get(self, path):
        return self.client.get(f'/admin/{path}', HTTP_HOST='localhost')

    def test_each_group_sees_only_its_models(self):
        from users.management.commands.setup_groups import GROUPS
        from django.contrib import admin
        registered = [(m._meta.app_label, m._meta.model_name) for m in admin.site._registry]
        for group, models in GROUPS.items():
            self.member(group)
            self.assertEqual(self.get('').status_code, 200)
            for app, model in registered:
                allowed = f'{app}.{model}' in models
                code = self.get(f'{app}/{model}/').status_code
                self.assertEqual(code, 200 if allowed else 403, f'{group}: {app}.{model}')

    def test_user_support_cannot_escalate(self):
        support = self.member('User Support')
        # staff, superusers and their own account are view-only, including the password page
        for target in (self.root, support):
            self.assertEqual(self.get(f'users/user/{target.pk}/password/').status_code, 403)
            self.client.post(f'/admin/users/user/{target.pk}/change/', {'email': 'x@example.com', 'name': 'x'}, HTTP_HOST='localhost')
            target.refresh_from_db()
            self.assertNotEqual(target.email, 'x@example.com')
        # privilege fields posted for an ordinary account are ignored
        self.client.post(f'/admin/users/user/{self.customer.pk}/change/', {
            'email': 'c@example.com', 'name': 'Renamed', 'is_active': 'on',
            'role': 'admin', 'is_staff': 'on', 'is_superuser': 'on',
        }, HTTP_HOST='localhost')
        self.customer.refresh_from_db()
        self.assertEqual((self.customer.name, self.customer.role, self.customer.is_staff, self.customer.is_superuser),
                         ('Renamed', 'team_member', False, False))
        # and for a new account
        r = self.client.post('/admin/users/user/add/', {
            'email': 'new@example.com', 'name': 'New', 'password1': 'Zq8!long-passphrase', 'password2': 'Zq8!long-passphrase',
            'role': 'admin', 'is_superuser': 'on', 'is_staff': 'on',
        }, HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 302)
        new = User.objects.get(email='new@example.com')
        self.assertEqual((new.role, new.is_staff, new.is_superuser), ('team_member', False, False))

    def test_command_is_idempotent_and_resets_hand_edits(self):
        from django.contrib.auth.models import Group, Permission
        from django.core.management import call_command
        from io import StringIO
        group = Group.objects.get(name='Read Only')
        before = set(group.permissions.values_list('pk', flat=True))
        group.permissions.add(Permission.objects.get(codename='delete_user'))
        call_command('setup_groups', stdout=StringIO())
        self.assertEqual(set(group.permissions.values_list('pk', flat=True)), before)
