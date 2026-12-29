"""Lists, downloads or restores a database backup made by core.backups. See BACKUPS.md."""
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import backups


class Command(BaseCommand):
    help = ('List database backups (--list), download one as a plain file (--to-file), or load one '
            'into a MySQL database (--into mysql://...). Refuses to overwrite the live database '
            'unless --replace-live-database is given too.')

    def add_arguments(self, parser):
        parser.add_argument('--list', action='store_true', help='List the most recent backups.')
        which = parser.add_mutually_exclusive_group()
        which.add_argument('--latest', action='store_true', help='Use the most recent backup.')
        which.add_argument('--key', help='Use this backup (a key from --list).')
        parser.add_argument('--to-file', help='Save the backup, decompressed, to this path (.sql or .sqlite3).')
        parser.add_argument('--into', help='Load the backup into this MySQL database: mysql://USER:PASS@HOST:PORT/NAME')
        parser.add_argument('--replace-live-database', action='store_true',
                            help='Allow --into to point at the database this site is running on.')
        parser.add_argument('--yes', action='store_true', help="Don't ask for confirmation.")

    def handle(self, *args, **options):
        cfg = backups.BackupConfig.from_env()
        if not cfg.enabled:
            raise CommandError('BACKUP_S3_BUCKET is not set.')
        client = backups.s3_client(cfg)

        if options['list']:
            for obj in backups.latest_db_backups(cfg, client):
                self.stdout.write(f"{obj['LastModified']:%Y-%m-%d %H:%M}  {obj['Size'] / 1024 / 1024:8.1f} MB  {obj['Key']}")
            return

        if not (options['to_file'] or options['into']):
            raise CommandError('Say what to do: --list, --to-file PATH or --into mysql://...')
        key = options['key']
        if options['latest'] or not key:
            latest = backups.latest_db_backups(cfg, client, limit=1)
            if not latest:
                raise CommandError(f'No backups found in {cfg.location}db/')
            key = latest[0]['Key']
        self.stdout.write(f'Backup: {key}')

        with tempfile.TemporaryDirectory() as tmp:
            gz = Path(tmp) / 'backup.gz'
            client.download_file(cfg.bucket, key, str(gz))
            expected = client.head_object(Bucket=cfg.bucket, Key=key).get('Metadata', {}).get('sha256')
            actual = backups.sha256_of(gz)
            if expected and expected != actual:
                raise CommandError(f'The download is damaged (sha256 {actual} but the backup recorded {expected}).')
            self.stdout.write('Checksum OK.' if expected else 'No checksum recorded for this backup.')

            if options['to_file']:
                backups.decompress(gz, options['to_file'])
                self.stdout.write(self.style.SUCCESS(f"Saved to {options['to_file']}"))

            if options['into']:
                if not key.endswith('.sql.gz'):
                    raise CommandError('Only MySQL (.sql.gz) backups can be loaded with --into; use --to-file for SQLite.')
                target = backups.env_mysql_url_details(options['into'])
                live = settings.DATABASES['default']
                if (target.get('HOST'), target.get('NAME')) == (live.get('HOST'), live.get('NAME')) \
                        and not options['replace_live_database']:
                    raise CommandError('That is the live database. Restore into a new, empty database first and '
                                       'check it; add --replace-live-database only when you mean to overwrite it.')
                if not options['yes']:
                    answer = input(f"Load {key} into database {target.get('NAME')} on {target.get('HOST')}? "
                                   'Tables in the backup are replaced. Type yes: ')
                    if answer.strip().lower() != 'yes':
                        raise CommandError('Cancelled.')
                # Same TLS rule as production settings: verify RDS with Amazon's bundle when present.
                ca = settings.BASE_DIR / 'global-bundle.pem'
                if ca.exists():
                    target.setdefault('OPTIONS', {})['ssl'] = {'ca': str(ca)}
                backups.restore_mysql(gz, target)
                self.stdout.write(self.style.SUCCESS(f"Restored into {target.get('NAME')}."))
