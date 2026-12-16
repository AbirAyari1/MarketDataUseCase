"""Accès aux données du schéma auth."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Role, User


class AuthRepository:
    def __init__(self, session: Session):
        self.session = session

    def user_by_email(self, email: str) -> User | None:
        return self.session.scalar(select(User).where(User.email == email.lower()))

    def user_by_id(self, user_id: int) -> User | None:
        return self.session.get(User, user_id)

    def roles_by_names(self, names: list[str]) -> list[Role]:
        return list(self.session.scalars(select(Role).where(Role.name.in_(names))))

    def role_by_name(self, name: str) -> Role | None:
        return self.session.scalar(select(Role).where(Role.name == name))

    def add(self, obj) -> None:
        self.session.add(obj)
