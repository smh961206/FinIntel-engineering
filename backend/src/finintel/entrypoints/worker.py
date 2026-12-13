"""Fake worker entrypoint; performs no paid or external requests."""

from finintel.config.models import Role
from finintel.fake_service import run


def main() -> None:
    run(Role.WORKER)


if __name__ == "__main__":
    main()
