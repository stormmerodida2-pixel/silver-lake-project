from django.core.management.base import BaseCommand, CommandError

from core.backups import run_backup


class Command(BaseCommand):
    help = ('Backs up the database (and uploads kept on this server) to BACKUP_S3_BUCKET right now. '
            'The nightly backup runs on its own; use this before a risky change or to test the setup.')

    def handle(self, *args, **options):
        run = run_backup()
        if run.status != 'ok':
            raise CommandError(f'Backup failed: {run.error}')
        self.stdout.write(self.style.SUCCESS(
            f'Backed up the database to {run.db_key} ({run.db_bytes / 1024 / 1024:.1f} MB, sha256 {run.db_sha256[:12]}…); '
            f'{run.media_files_copied} new upload(s) copied; {run.old_backups_deleted} old backup(s) deleted.'))
