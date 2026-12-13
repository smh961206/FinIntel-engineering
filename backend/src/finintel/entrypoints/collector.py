"""Fake collector entrypoint; performs no platform or network requests."""

from finintel.config.models import Role
from finintel.fake_service import run


def main() -> None:
    run(Role.COLLECTOR)


if __name__ == "__main__":
    main()
