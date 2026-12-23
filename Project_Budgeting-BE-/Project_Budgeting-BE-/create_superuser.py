"""Create the single initial superuser from environment variables (non-interactive setups).

No credentials live in this file. Preferred, interactive way:

    python manage.py createsuperuser

Non-interactive (e.g. a server bootstrap), with the three variables set in the
environment - never commit them:

    DJANGO_SUPERUSER_USERNAME, DJANGO_SUPERUSER_EMAIL, DJANGO_SUPERUSER_PASSWORD
    python manage.py shell < create_superuser.py

Does nothing if any superuser already exists, so it never creates a second admin.
"""
import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password

User = get_user_model()

required = ("DJANGO_SUPERUSER_USERNAME", "DJANGO_SUPERUSER_EMAIL", "DJANGO_SUPERUSER_PASSWORD")
missing = [name for name in required if not os.environ.get(name, "").strip()]

if User.objects.filter(is_superuser=True).exists():
    print("A superuser already exists - nothing to do.")
elif missing:
    print("Not created. Set " + ", ".join(missing) + " in the environment, "
          "or run: python manage.py createsuperuser")
else:
    username = os.environ["DJANGO_SUPERUSER_USERNAME"].strip()
    email = os.environ["DJANGO_SUPERUSER_EMAIL"].strip()
    password = os.environ["DJANGO_SUPERUSER_PASSWORD"]
    validate_password(password)  # same rules as everywhere else (length, common, numeric)
    User.objects.create_superuser(username=username, email=email, password=password)
    print("Superuser created.")
