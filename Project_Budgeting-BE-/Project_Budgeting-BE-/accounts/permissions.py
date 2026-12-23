"""Who may manage accounts and roles.

An "admin" is a Django superuser, or an active user holding the existing
Budgeting role named "Admin" (case-insensitive) - the same role the frontend
already treats as admin (userRole === 'admin'). Everyone else is an employee:
they can log in and use the modules their roles allow, but cannot create,
edit, deactivate or re-role other accounts.
"""
from rest_framework.permissions import BasePermission

ADMIN_ROLE_NAME = "admin"


def is_account_admin(user) -> bool:
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    roles = getattr(user, "roles", None)
    if roles is None:
        return False
    return roles.filter(is_active=True, role_name__iexact=ADMIN_ROLE_NAME).exists()


def role_names_for_frontend(user):
    """The user's role names, with "Admin" first for an admin.

    The frontend picks the screen set from the first role name (roles[0]), so a
    superuser with no roles - e.g. one made with createsuperuser - would land on
    the employee screens, and a Manager+Admin user could too. Response only:
    nothing is stored.
    """
    names = [role.role_name for role in user.roles.all()]
    if is_account_admin(user):
        admin = next((n for n in names if n.lower() == ADMIN_ROLE_NAME), "Admin")
        names = [admin] + [n for n in names if n != admin]
    return names


class IsAccountAdmin(BasePermission):
    """Allows the request only for an admin (see module docstring)."""

    message = "Only an administrator can perform this action."

    def has_permission(self, request, view):
        return is_account_admin(request.user)


def user_has_any_role(user, role_names) -> bool:
    """True if `user` holds any of `role_names` (active roles, case-insensitive).

    An account admin (superuser, or holder of the "Admin" role) counts as
    holding "Admin". Login already sends such a user to the admin screens
    (role_names_for_frontend puts "Admin" first), so the APIs those screens
    call must agree, or a superuser with no Role rows gets the admin
    dashboard and then 403 from every API on it.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    wanted = {name.lower() for name in role_names}
    if ADMIN_ROLE_NAME in wanted and is_account_admin(user):
        return True
    roles = getattr(user, "roles", None)
    if roles is None:
        return False
    return any(
        name.lower() in wanted
        for name in roles.filter(is_active=True).values_list("role_name", flat=True)
    )


class HasAnyRole(BasePermission):
    """Base class: allow only users holding one of `allowed_roles`.

    Subclasses set `allowed_roles`. DRF answers 401 when the request is not
    authenticated and 403 (with `message`) when it is but the role is missing.
    """

    allowed_roles: tuple = ()
    message = "You do not have permission to view this data."

    def has_permission(self, request, view):
        return user_has_any_role(request.user, self.allowed_roles)


class IsAdminOrManager(HasAnyRole):
    """Admin, Manager or Project Manager - the organisation dashboard roles."""

    allowed_roles = ("Admin", "Manager", "Project Manager")
    message = "Only administrators and managers can view the organisation dashboard."


class IsAdminOrProjectManager(HasAnyRole):
    """Admin or Project Manager - the existing timesheet-review roles."""

    allowed_roles = ("Admin", "Project Manager")
    message = "Only administrators and project managers can view the team timesheet summary."


class IsAuthenticatedReadAdminWrite(BasePermission):
    """Any logged-in user may read (GET/HEAD/OPTIONS); only an admin may write."""

    message = "Only an administrator can perform this action."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        return is_account_admin(user)
