from enum import Enum


class UserRole(str, Enum):
    SUPER_ADMIN = "super_admin"
    MASTER_ADMIN = "master_admin"
    ADMIN = "admin"
    SUB_ADMIN = "sub_admin"
    USER = "user"


ROLE_LABELS = {
    UserRole.SUPER_ADMIN: "Super Admin",
    UserRole.MASTER_ADMIN: "Master Admin",
    UserRole.ADMIN: "Admin",
    UserRole.SUB_ADMIN: "Sub Admin",
    UserRole.USER: "User",
}

ROLE_ORDER = (
    UserRole.SUPER_ADMIN,
    UserRole.MASTER_ADMIN,
    UserRole.ADMIN,
    UserRole.SUB_ADMIN,
    UserRole.USER,
)

FULL_ACCESS_ROLES = {
    UserRole.SUPER_ADMIN.value,
    UserRole.MASTER_ADMIN.value,
}

DASHBOARD_ROLES = FULL_ACCESS_ROLES | {
    UserRole.ADMIN.value,
    UserRole.SUB_ADMIN.value,
}

MASTER_ASSIGNABLE = {
    UserRole.ADMIN.value,
    UserRole.SUB_ADMIN.value,
    UserRole.USER.value,
}


def assignable_role_values(actor_role: str) -> list[str]:
    if actor_role == UserRole.SUPER_ADMIN.value:
        allowed = {role.value for role in UserRole}
    elif actor_role == UserRole.MASTER_ADMIN.value:
        allowed = MASTER_ASSIGNABLE
    else:
        return []
    return [role.value for role in ROLE_ORDER if role.value in allowed]


def can_edit_target(actor_role: str, target_role: str, is_self: bool) -> bool:
    if is_self or actor_role not in FULL_ACCESS_ROLES:
        return False
    if actor_role == UserRole.SUPER_ADMIN.value:
        return True
    return target_role in MASTER_ASSIGNABLE


def role_change_error(
    actor_role: str,
    target_role: str,
    new_role: str,
    is_self: bool,
) -> str | None:
    if not can_edit_target(actor_role, target_role, is_self):
        if is_self and actor_role in FULL_ACCESS_ROLES:
            return "You cannot change your own role"
        if actor_role == UserRole.MASTER_ADMIN.value and target_role not in MASTER_ASSIGNABLE:
            return "A Master Admin cannot change Super Admin or Master Admin accounts"
        return "You cannot change this user's role"
    if new_role not in assignable_role_values(actor_role):
        if actor_role == UserRole.MASTER_ADMIN.value:
            return "A Master Admin cannot assign the Super Admin or Master Admin role"
        return "You cannot assign that role"
    return None


def role_grant_error(actor_role: str, new_role: str) -> str | None:
    if actor_role not in FULL_ACCESS_ROLES:
        return "Only a Super Admin or Master Admin can create users"
    if new_role not in assignable_role_values(actor_role):
        if actor_role == UserRole.MASTER_ADMIN.value:
            return "A Master Admin cannot create Super Admin or Master Admin accounts"
        return "You cannot assign that role"
    return None
