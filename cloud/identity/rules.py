"""The decision itself: may this role do this action in this app? Without database and network, so it is easy to test."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping


@dataclasses.dataclass(frozen=True)
class Permission:
    """One cell of the permission matrix.

    Attributes:
        apps: Apps in which the action is allowed.
        works_offline: True if it is part of the offline pass.
        needs_consent: True if an owner must have opened the shop for medoRa staff.
    """

    apps: frozenset[str]
    works_offline: bool = False
    needs_consent: bool = False


def refusal_reason(
    permissions: Mapping[str, Permission], action: str, app: str, has_consent: bool
) -> str | None:
    """Decide about one action.

    Example: a cashier asks for "audit.read". The cashier's row has no such cell, so the answer is a refusal.

    Args:
        permissions: The acting role's row of the matrix, by action.
        action: What the person wants to do.
        app: The app the request comes from.
        has_consent: True if an owner's approval is open right now for this person and this shop.

    Returns:
        None if it is allowed, otherwise the reason to show.
    """
    permission = permissions.get(action)
    if permission is None:
        return f"your role does not allow {action}"
    if app not in permission.apps:
        return f"{action} is not possible in the {app} app"
    if permission.needs_consent and not has_consent:
        return f"{action} needs the owner's approval, and there is none or it has ended"
    return None
