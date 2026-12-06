"""The signed-in user and the role hierarchy."""

from __future__ import annotations

from dataclasses import dataclass, field

# Each role includes the ones before it.
ROLE_ORDER: tuple[str, ...] = ("viewer", "operator", "admin")


def highest_role(roles: set[str] | frozenset[str] | list[str]) -> str | None:
    held = [r for r in ROLE_ORDER if r in roles]
    return held[-1] if held else None


@dataclass(frozen=True)
class User:
    username: str
    name: str | None = None
    email: str | None = None
    roles: frozenset[str] = field(default_factory=frozenset)
    source: str = "directory"  # directory (Active Directory), local, api-key, signed-link, anonymous

    @property
    def level(self) -> int:
        """Index of the highest role held, -1 for none."""
        return max((ROLE_ORDER.index(r) for r in self.roles if r in ROLE_ORDER), default=-1)

    def has_role(self, role: str) -> bool:
        return self.level >= ROLE_ORDER.index(role)

    @property
    def effective_roles(self) -> list[str]:
        return list(ROLE_ORDER[: self.level + 1])

    @property
    def display_name(self) -> str:
        return self.name or self.username


ANONYMOUS_ADMIN = User(
    username="anonymous", name="Authentication disabled", roles=frozenset({"admin"}), source="anonymous"
)
