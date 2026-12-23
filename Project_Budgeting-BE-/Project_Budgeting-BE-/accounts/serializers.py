
from rest_framework import serializers
from django.contrib.auth import get_user_model, authenticate
from django.contrib.auth.hashers import make_password
from django.core.mail import send_mail, EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.cache import cache
from rest_framework_simplejwt.tokens import RefreshToken
from accounts.models import Account, PasswordResetOTP
import pytz
from django.db.models import Q
from rest_framework.validators import UniqueValidator
from roles.models import Role
from product_group.models import Product_Services
import uuid
import logging

User = get_user_model()
logger = logging.getLogger(__name__)

LOGIN_NAME_AMBIGUOUS = "More than one person has that name. Sign in with your username or email."


def find_login_account(identifier):
    """The account a login identifier (username, email or name) refers to.

    Checked in order: exact username, exact email, name (first / last / "first last"), then the
    first word as a first name. Within each step an account that can sign in (active, with a
    password) wins over one that can't: the AIRA HRMS sync creates inactive, password-less
    placeholder accounts for employees, and those often share a name with a real login - they
    must never hide it. A name shared by several real logins is ambiguous (ask for username /
    email). Returns None when nothing matches; an inactive account when that's all there is.
    """
    ident = (identifier or "").strip()
    if not ident:
        return None
    words = ident.split()
    name_q = Q(first_name__iexact=ident) | Q(last_name__iexact=ident)
    if len(words) >= 2:
        name_q |= Q(first_name__iexact=words[0], last_name__iexact=" ".join(words[1:]))
    steps = [
        (Q(username__iexact=ident), False),
        (Q(email__iexact=ident), False),
        (name_q, True),
    ]
    if len(words) >= 2:
        steps.append((Q(first_name__iexact=words[0]), True))

    fallback = None
    for query, by_name in steps:
        matches = list(Account.objects.filter(query).order_by("pk")[:50])
        can_login = [a for a in matches if a.is_active and a.has_usable_password()]
        if len(can_login) == 1 or (can_login and not by_name):
            return can_login[0]
        if can_login:
            raise serializers.ValidationError({"error": LOGIN_NAME_AMBIGUOUS})
        if fallback is None and matches:
            fallback = matches[0]
    return fallback


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(required=True)
    password = serializers.CharField(write_only=True, required=True)

    def validate(self, attrs):
        identifier = attrs.get("identifier").strip()
        password = attrs.get("password")

        # Username, email or name - a real login is preferred over HRMS placeholder accounts.
        user = find_login_account(identifier)

        if not user:
            raise serializers.ValidationError({"error": "User not found."})

        if not user.is_active:
            raise serializers.ValidationError({"error": "Your account is inactive. Please contact admin."})

        # ✅ authenticate always needs username internally
        auth_user = authenticate(username=user.username, password=password)

        if not auth_user:
            raise serializers.ValidationError({"error": "Invalid password."})

        refresh = RefreshToken.for_user(auth_user)

        return {
            "access": str(refresh.access_token),
            "refresh": refresh,
            "user": {
                "id": auth_user.id,
                "email": auth_user.email,
                "username": auth_user.username,
                "first_name": auth_user.first_name,
                "last_name": auth_user.last_name,
            }
        }

class OTPRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False, allow_blank=True)

    def validate(self, attrs):
        email = attrs.get("email", "").strip()
        if not email:
            raise serializers.ValidationError({"error": "Invalid email"})
        
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            raise serializers.ValidationError({"error": "Email not registered"})
        
        self._user = user
        attrs["email"] = email
        return attrs

    def save(self, **kwargs):
        # Check if user is in cooldown (10 min block after 3 attempts)
        cooldown_key = f"otp_cooldown_{self._user.id}"
        if cache.get(cooldown_key):
            raise serializers.ValidationError({"error": "Too many attempts. Please wait 10 minutes to resend otp"})
        
        # Check attempt count
        attempt_key = f"otp_attempts_{self._user.id}"
        attempts = cache.get(attempt_key, 0)
        
        if attempts >= 3:
            # Block for 10 minutes
            cache.set(cooldown_key, True, timeout=600)  # 10 minutes
            cache.delete(attempt_key)
            raise serializers.ValidationError({"error": "Too many attempts. Please wait 10 minutes to resend otp"})
        
        # Check basic rate limit (60 seconds between requests)
        rate_key = f"otp_req_{self._user.id}"
        if cache.get(rate_key):
            raise serializers.ValidationError({"error": "Wait one minute before requesting new otp"})
        
        # Increment attempt counter
        cache.set(attempt_key, attempts + 1, timeout=600)  # Track attempts for 10 minutes
        
        # Create and send OTP
        otp_obj, raw_code = PasswordResetOTP.create_for_user(self._user, length=4)
        cache.set(rate_key, True, timeout=60)
        
        subject = getattr(settings, "PASSWORD_RESET_SUBJECT", "Password Reset OTP")
        minutes = getattr(settings, "PASSWORD_RESET_OTP_EXPIRY_MINUTES", 2)
        msg = f"Your OTP is {raw_code}. Expires in {minutes} minutes."
        from_email = getattr(settings, "DEFAULT_FROM_EMAIL", None)
        try:
            send_mail(subject, msg, from_email, [self.validated_data["email"]], fail_silently=False)
        except Exception as mail_err:
            # Sending failed server-side (e.g. bad SMTP credentials) - don't
            # hold the caller to the 60s rate limit for an OTP they never
            # received, and surface a clean error instead of a raw 500.
            cache.delete(rate_key)
            logger.warning(f"Failed to send OTP email to {self.validated_data['email']}: {mail_err}")
            raise serializers.ValidationError({"error": "Failed to send OTP email. Please try again shortly or contact support."})
        ist = pytz.timezone('Asia/Kolkata')
        otp_sent_at_ist = otp_obj.created_at.astimezone(ist)

        return {
            "sent": True,
            "otp_sent_at": otp_sent_at_ist.isoformat()
        }

class OTPVerifySerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField()

    def validate(self, attrs):
        email = attrs.get("email")
        raw = attrs.get("otp", "").strip()
        if not raw.isdigit() or len(raw) != 4:
            raise serializers.ValidationError({"error": "Invalid OTP format"})

        user = User.objects.filter(email__iexact=email).first()
        if not user:
            raise serializers.ValidationError({"error": "Email not registered"})

        # Get the most recent active OTP
        otp_obj = PasswordResetOTP.active_qs_for_user(user).order_by('-created_at').first()
        
        if not otp_obj:
            # No active OTP found - check if they're entering an old/expired code
            # Try to find ANY recent OTP (within last 10 minutes) to give better error
            from datetime import timedelta
            from django.utils import timezone
            recent_cutoff = timezone.now() - timedelta(minutes=10)
            any_recent = PasswordResetOTP.objects.filter(
                user=user, 
                created_at__gt=recent_cutoff
            ).order_by('-created_at').first()
            
            if any_recent:
                # They have a recent OTP but it's either expired or used
                from django.contrib.auth.hashers import check_password
                if check_password(raw, any_recent.code_hash):
                    # They entered the correct code but it's expired/used
                    raise serializers.ValidationError({"error": "OTP has expired"})
                else:
                    # Wrong code
                    raise serializers.ValidationError({"error": "Invalid OTP"})
            else:
                raise serializers.ValidationError({"error": "OTP has expired"})
        
        # Check if expired
        if otp_obj.expired():
            raise serializers.ValidationError({"error": "OTP has expired"})
        
        # Check if already used
        if otp_obj.is_used:
            raise serializers.ValidationError({"error": "OTP already used"})
        
        # Verify the code
        from django.contrib.auth.hashers import check_password
        if not check_password(raw, otp_obj.code_hash):
            raise serializers.ValidationError({"error": "Invalid OTP"})
        
        # Mark as verified
        otp_obj.is_verified = True
        otp_obj.save(update_fields=["is_verified"])
        attrs["reset_token"] = str(otp_obj.token)
        attrs["user_id"] = user.id
        return attrs


class ResetPasswordSerializer(serializers.Serializer):
    reset_token = serializers.UUIDField()
    new_password = serializers.CharField(write_only=True)
    confirm_password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        np = attrs.get("new_password", "")
        cp = attrs.get("confirm_password", "")
        if np != cp:
            raise serializers.ValidationError({"error": "Passwords do not match"})
        if len(np) < 8:
            raise serializers.ValidationError({"error": "Invalid password (min 8 chars)"})
        attrs["valid_pw"] = np
        return attrs

    def save(self, **kwargs):
        token = self.validated_data["reset_token"]
        try:
            otp_obj = PasswordResetOTP.objects.get(token=token, is_verified=True, is_used=False)
        except PasswordResetOTP.DoesNotExist:
            raise serializers.ValidationError({"error": "Invalid or used reset token"})

        if otp_obj.expired():
            raise serializers.ValidationError({"error": "Reset token expired"})

        user = otp_obj.user
        user.password = make_password(self.validated_data["valid_pw"])
        user.save(update_fields=["password"])
        otp_obj.mark_used()
        return {"reset": True}

class ResendOTPSerializer(serializers.Serializer):
    gmail = serializers.EmailField()

    def validate_gmail(self, value):
        user = Account.objects.filter(gmail__iexact=value).first() or \
               User.objects.filter(email__iexact=value).first()
        if not user:
            raise serializers.ValidationError({"error": "Email not registered"})
        self._user = user
        return value

    def save(self, **kwargs):
        # Check cooldown
        cooldown_key = f"otp_cooldown_{self._user.id}"
        if cache.get(cooldown_key):
            raise serializers.ValidationError({"error": "Too many attempts. Please wait 10 minutes to resend otp"})
        
        # Check attempt count
        attempt_key = f"otp_attempts_{self._user.id}"
        attempts = cache.get(attempt_key, 0)
        
        if attempts >= 3:
            cache.set(cooldown_key, True, timeout=600)
            cache.delete(attempt_key)
            raise serializers.ValidationError({"error": "Too many attempts. Please wait 10 minutes to resend otp"})
        
        # Increment attempts
        cache.set(attempt_key, attempts + 1, timeout=600)
        
        # ✅ UNCOMMENT THIS - Invalidate old OTPs so only new one is valid
        PasswordResetOTP.objects.filter(user=self._user, is_used=False).update(is_used=True)
        
        otp_obj, raw_code = PasswordResetOTP.create_for_user(self._user, length=4)
        
        subject = getattr(settings, "PASSWORD_RESET_SUBJECT", "Password Reset OTP")
        minutes = getattr(settings, "PASSWORD_RESET_OTP_EXPIRY_MINUTES", 2)
        msg = f"Your OTP is {raw_code}. Expires in {minutes} minutes."
        from_email = getattr(settings, "DEFAULT_FROM_EMAIL", None)
        try:
            send_mail(subject, msg, from_email, [self.validated_data["gmail"]], fail_silently=False)
        except Exception as mail_err:
            logger.warning(f"Failed to send OTP resend email to {self.validated_data['gmail']}: {mail_err}")
            raise serializers.ValidationError({"error": "Failed to send OTP email. Please try again shortly or contact support."})

        ist = pytz.timezone('Asia/Kolkata')
        otp_sent_at_ist = otp_obj.created_at.astimezone(ist)

        return {
            "resent": True,
            "otp_sent_at": otp_sent_at_ist.isoformat()
        }


class UserListSerializer(serializers.ModelSerializer):
    roles = serializers.SerializerMethodField()
    username = serializers.SerializerMethodField()
    modules = serializers.PrimaryKeyRelatedField(
        many=True,
        read_only=True
    )

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "first_name",
            "last_name",
            "email",
            "position",
            "modules",
            "charges_per_hour",
            "roles",
            'profile_picture',
            "is_active",
            "languages"
        ]

    def get_username(self, obj):
        return obj.display_name

    def get_roles(self, obj):
        return [r.id for r in obj.roles.all()]
        


class UserDetailSerializer(serializers.ModelSerializer):
    roles = serializers.SerializerMethodField()
    username = serializers.SerializerMethodField()

    class Meta:
        model = Account
        fields = [
            "id",
            "username",
            "first_name",
            "last_name",
            "email",
            "position",
            "modules",
            "charges_per_hour",
            "profile_picture",
            "roles",
            "languages",
            "created_at",
            "modified_at",
            "is_active",
        ]
    def get_username(self, obj):
        # 🔥 always show full name
        return obj.display_name

    def get_roles(self, obj):
        return [r.id for r in obj.roles.all()]
    


class UserCreateSerializer(serializers.ModelSerializer):
    roles = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(),   # allow lookup
        many=True,
        required=True,
        allow_empty=False,
        error_messages={
            'required': 'The roles field is required.',
            'allow_empty': 'At least one role must be selected.',
        }
    )

    email = serializers.EmailField(
        required=True,
        validators=[
            UniqueValidator(
                queryset=Account.objects.all(),
                message="A user with this email already exists."
            )
        ]
    )

    first_name = serializers.CharField(required=True)
    position = serializers.CharField(required=True)

    modules = serializers.PrimaryKeyRelatedField(
        queryset=Product_Services.objects.all(),
        many=True,
        required=True,
        allow_empty=False,
        error_messages={
            "required": "At least one module must be selected.",
            "allow_empty": "At least one module must be selected.",
        }
    )


    charges_per_hour = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=True
    )
    currency = serializers.ChoiceField(
        choices=[("INR", "INR"), ("USD", "USD"), ("EUR", "EUR")],
        required=False,
        default="INR"
    )

    class Meta:
        model = Account
        fields = [
            # "username"
            "first_name",
            "last_name",
            "email",
            "position",
            "modules",
            "charges_per_hour",
            "currency", 
            "roles",
            "profile_picture",
            "languages",
            "is_active",
        ]

    # 🔒 BLOCK INACTIVE ROLES
    def validate_roles(self, roles):
        inactive_roles = [r.role_name for r in roles if not r.is_active]

        if inactive_roles:
            raise serializers.ValidationError(
                f"Inactive roles cannot be assigned: {', '.join(inactive_roles)}."
            )

        return roles

    def validate_charges_per_hour(self, value):
        if value < 0:
            raise serializers.ValidationError(
                "Charges per hour must be positive."
            )
        return value

    def create(self, validated_data):
        import random
        import string

        roles = validated_data.pop("roles")
        modules = validated_data.pop("modules")
        email = validated_data.pop("email").lower().strip()

        # 🔥 create username from first + last name
        first_name = validated_data.get("first_name", "").strip().lower()
        last_name = validated_data.get("last_name", "").strip().lower()

        base_username = f"{first_name}{last_name}".replace(" ", "")
        username = base_username

        # Ensure username uniqueness (VERY IMPORTANT)
        counter = 1
        while Account.objects.filter(username=username).exists():
            username = f"{base_username}{counter}"
            counter += 1

        # Auto password generation
        password = ''.join(
            random.choices(string.ascii_letters + string.digits, k=10)
        )

        user = Account.objects.create_user(
            username=username,
            email=email,
            password=password,
            **validated_data
        )

        # Assign ManyToMany fields
        user.roles.set(roles)
        user.modules.set(modules)

        # Auto staff if Admin
        user.is_staff = any(role.role_name == "Admin" for role in roles)
        user.save(update_fields=["is_staff"])

        # Send Email - professional HTML welcome email with the production
        # login URL (never localhost) built from EMPLOYEE_PORTAL_URL.
        context = {
            "company_name": settings.COMPANY_NAME,
            "company_logo": settings.COMPANY_LOGO_URL,
            "company_email": settings.COMPANY_EMAIL,
            "company_phone": settings.COMPANY_PHONE,
            "company_website": settings.COMPANY_WEBSITE,
            "employee_name": user.get_full_name() or user.username,
            "employee_id": user.id,
            "position": user.position,
            "department": "",
            "username_or_email": user.email or user.username,
            "temporary_password": password,
            "production_login_url": settings.EMPLOYEE_PORTAL_URL,
        }
        html_message = render_to_string("emails/accounts/employee_account_created.html", context)
        plain_message = strip_tags(html_message)
        email = EmailMultiAlternatives(
            subject=f"Welcome to {settings.COMPANY_NAME} – Your Employee Account Details",
            body=plain_message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email.attach_alternative(html_message, "text/html")
        # Reported by the view (welcome_email_sent): True only when the mail server accepted it.
        self.welcome_email_sent = False
        self.welcome_email_error = None
        try:
            email.send(fail_silently=False)
            self.welcome_email_sent = True
        except Exception as mail_err:
            # The account is already created at this point; a mail-server
            # failure (e.g. bad SMTP credentials) shouldn't turn a
            # successful creation into a 500 with an orphaned, credential-less
            # account. Surface it as a warning instead of raising.
            from myproject.email_backend import describe_email_error
            self.welcome_email_error = describe_email_error(mail_err)[0]
            logger.warning(f"Failed to send welcome email to {user.email}: {mail_err}")

        return user


from rest_framework import serializers
from .models import Vendor


class VendorSerializer(serializers.ModelSerializer):
    """Legacy /api/accounts/vendors/ create / update. Only basic contact fields are writable:
    the workflow status, reference number and approval fields are read-only, so this endpoint
    can't create (or flip a vendor into) an APPROVED vendor - new vendors start as onboarding
    drafts and go through submission and approval like every other vendor."""

    class Meta:
        model = Vendor
        fields = (
            "id", "name", "first_name", "middle_name", "last_name", "vendor_type", "email", "phone",
            "contact_person_name", "is_active", "status", "vendor_reference_no", "submitted_at", "approved_at",
            "created_at", "updated_at",
        )
        read_only_fields = ("status", "vendor_reference_no", "submitted_at", "approved_at", "created_at", "updated_at")
        # Uniqueness is checked in validate() (also when the name is built from the name parts).
        # Only the name is required; the vendor type can be filled in later during onboarding.
        extra_kwargs = {
            "name": {"required": False, "validators": []},
            "vendor_type": {"required": False, "allow_blank": True},
        }

    def validate(self, attrs):
        from core.onboarding_validation import clean_phone

        errors = {}
        parts = ("first_name", "middle_name", "last_name")
        if any(p in attrs for p in parts):
            values = {p: (attrs.get(p, getattr(self.instance, p, "")) or "").strip() for p in parts}
            attrs.update(values)
            attrs["name"] = Vendor.build_name(values["first_name"], values["middle_name"], values["last_name"])
        if self.instance is None or "name" in attrs:
            name = (attrs.get("name", getattr(self.instance, "name", "")) or "").strip()
            if not name:
                errors["name"] = "A vendor name is required."
            elif Vendor.objects.filter(name=name).exclude(pk=getattr(self.instance, "pk", None)).exists():
                errors["name"] = f'A vendor named "{name}" already exists.'
        type_error = Vendor.retired_vendor_type_error(attrs.get("vendor_type"), self.instance)
        if type_error:
            errors["vendor_type"] = type_error
        clean_phone(attrs, "phone", errors, country="IN")
        if errors:
            raise serializers.ValidationError(errors)
        return attrs









