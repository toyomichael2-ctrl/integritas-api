from rest_framework import permissions


def _roles(user):
    """Every role a user holds, lower-cased: the main role plus the roles list."""
    roles = {str(getattr(user, "role", "") or "").lower()}
    roles.update(str(r).lower() for r in (getattr(user, "roles_list", None) or []))
    roles.discard("")
    return roles


def is_admin(user):
    """Admins: Django superusers and staff, or users holding the admin or super_admin role."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if user.is_superuser or user.is_staff:
        return True
    return bool(_roles(user) & {"admin", "super_admin"})


def is_staff_member(user):
    """Admins plus support staff."""
    return is_admin(user) or bool(
        user and getattr(user, "is_authenticated", False) and user.is_active and "support" in _roles(user)
    )


def is_tutor(user):
    return bool(user and getattr(user, "is_authenticated", False) and user.is_active and "tutor" in _roles(user))


class IsAdminRole(permissions.BasePermission):
    """Admins only."""
    message = "Only administrators can do this."

    def has_permission(self, request, view):
        return is_admin(getattr(request, "user", None))


class IsStaffRole(permissions.BasePermission):
    """Admins and support staff."""
    message = "Only platform staff can do this."

    def has_permission(self, request, view):
        return is_staff_member(getattr(request, "user", None))


class IsAdminOrTutorRole(permissions.BasePermission):
    """Admins and tutors. Views must still check that a tutor is assigned to the lesson they change."""
    message = "Only administrators and tutors can do this."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return is_admin(user) or is_tutor(user)


class ReadOnlyOrAdmin(permissions.BasePermission):
    """Anyone may read; only admins may change anything."""
    message = "Only administrators can do this."

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return is_admin(getattr(request, "user", None))
