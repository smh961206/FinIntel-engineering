"""Fake scheduler entrypoint; performs no business scheduling mutations."""

from finintel.config.models import Role
from finintel.fake_service import run


def main() -> None:
    run(Role.SCHEDULER)


if __name__ == "__main__":
    main()
