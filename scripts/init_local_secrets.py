"""Explicit operator action; creates development secrets without printing values.
Never overwrites existing files. Production ownership/ACL must be reviewed on host.
"""
import argparse, os, secrets
from pathlib import Path

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--directory', type=Path, default=Path('secrets'))
    p.add_argument('--confirm-local-init', action='store_true', required=True)
    args = p.parse_args()
    root = args.directory
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise SystemExit('Refusing non-directory/symlink secret root')
    for name in ('db_admin','db_owner','db_app','db_backup','platform_key','provider_key','session_key'):
        path = root/name
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            print(f'{name}: exists; unchanged')
            continue
        with os.fdopen(fd, 'w') as f:
            f.write(secrets.token_urlsafe(48) if name.startswith('db_') else secrets.token_hex(32))
        print(f'{name}: created (value not displayed)')
    print('Review ownership and ACLs for container UID/GID and DB process; do not chmod 777.')
if __name__ == '__main__':
    main()
