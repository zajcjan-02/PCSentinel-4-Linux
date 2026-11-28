import argparse
import getpass

from .auth import set_password
from .config import ROOT, Settings
from .storage import Store


def main():
    parser = argparse.ArgumentParser(description='Local PC Sentinel setup; passwords are never command arguments.')
    parser.add_argument('--password', action='store_true', help='Prompt securely for a new administrator password')
    args = parser.parse_args()
    settings = Settings()
    settings.data_dir.chmod(0o700)
    if (ROOT / '.env').exists():
        (ROOT / '.env').chmod(0o600)
    if args.password or not settings.auth_file.exists():
        password = getpass.getpass('New PC Sentinel administrator password (12+ characters): ')
        if password != getpass.getpass('Confirm password: '):
            raise SystemExit('Passwords do not match.')
        set_password(settings.auth_file, password)
        with Store(settings.data_dir / 'sentinel.sqlite3').connect() as db:
            db.execute('DELETE FROM sessions')
        print('Administrator password saved as a salted scrypt hash. Existing sessions revoked.')
    settings.auth_file.chmod(0o600)


if __name__ == '__main__':
    main()
