"""Nightly off-server backups: the database (and uploaded files kept on the server's own disk)
copied to a separate S3 bucket, so losing the server, its disk or the database doesn't lose
SilverLake's bookings, payments and invoices.

- Database: MySQL is dumped with mysqldump (--single-transaction: a consistent copy taken
  without locking the site) and gzipped; SQLite (local development) is copied with SQLite's own
  backup API. Secrets kept encrypted in the database (Daraja keys, the KRA eTIMS key) stay
  encrypted in the dump - only FIELD_ENCRYPTION_KEY can read them, and it is never in a backup.
- Uploads: when MEDIA is on the server's disk (no AWS_STORAGE_BUCKET_NAME), every file not yet
  in the backup bucket is copied there. Files already on S3 are left to S3.
- Keeps every backup for BACKUP_KEEP_DAYS days, plus the first one of each month for
  BACKUP_KEEP_MONTHS months; older ones are deleted.
- The background scheduler (payments.scheduler) calls maybe_run_scheduled_backup() every tick:
  once a day after BACKUP_HOUR (Kenya time), with up to two retries an hour apart. A failure
  notifies superadmins, emails ADMINS and shows on Admin > System Health.

Configured only from environment variables (settings/.env on the server):
  BACKUP_S3_BUCKET (required to switch backups on), BACKUP_S3_PREFIX (default silverlake/),
  BACKUP_S3_REGION, BACKUP_S3_ENDPOINT_URL (for non-AWS S3), BACKUP_AWS_ACCESS_KEY_ID /
  BACKUP_AWS_SECRET_ACCESS_KEY (default: the server's own AWS credentials), BACKUP_HOUR (2),
  BACKUP_KEEP_DAYS (30), BACKUP_KEEP_MONTHS (12).
Restoring: python manage.py restore_backup --help, and BACKUPS.md."""
import gzip
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import traceback
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(hours=1)
STUCK_AFTER = timedelta(hours=2)  # a run still "running" this long was cut off (restart, crash)
DUMP_DONE_MARKER = b'-- Dump completed'


class BackupError(Exception):
    pass


@dataclass
class BackupConfig:
    bucket: str = ''
    prefix: str = 'silverlake/'
    region: str = ''
    endpoint_url: str = ''
    access_key: str = ''
    secret_key: str = ''
    hour: int = 2
    keep_days: int = 30
    keep_months: int = 12

    @classmethod
    def from_env(cls):
        from decouple import config

        prefix = config('BACKUP_S3_PREFIX', default='silverlake/').strip().strip('/')
        return cls(
            bucket=config('BACKUP_S3_BUCKET', default='').strip(),
            prefix=f'{prefix}/' if prefix else '',
            region=config('BACKUP_S3_REGION', default='').strip(),
            endpoint_url=config('BACKUP_S3_ENDPOINT_URL', default='').strip(),
            access_key=config('BACKUP_AWS_ACCESS_KEY_ID', default='').strip(),
            secret_key=config('BACKUP_AWS_SECRET_ACCESS_KEY', default='').strip(),
            hour=config('BACKUP_HOUR', default=2, cast=int),
            keep_days=config('BACKUP_KEEP_DAYS', default=30, cast=int),
            keep_months=config('BACKUP_KEEP_MONTHS', default=12, cast=int),
        )

    @property
    def enabled(self):
        return bool(self.bucket)

    @property
    def location(self):
        return f's3://{self.bucket}/{self.prefix}'


def s3_client(cfg):
    import boto3

    kwargs = {}
    if cfg.region:
        kwargs['region_name'] = cfg.region
    if cfg.endpoint_url:
        kwargs['endpoint_url'] = cfg.endpoint_url
    if cfg.access_key and cfg.secret_key:
        kwargs['aws_access_key_id'] = cfg.access_key
        kwargs['aws_secret_access_key'] = cfg.secret_key
    return boto3.client('s3', **kwargs)


# --- Dumping the database -------------------------------------------------------------------------

def _mysql_binary(*names):
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    raise BackupError(f'{names[-1]} is not installed on this server (see the Dockerfile).')


def _option_value(value):
    """Quote a value for a MySQL/MariaDB options file. Unquoted, a `#` starts a comment and
    surrounding spaces are dropped, so a password like `p@ss w0rd#1` would be cut short."""
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def mysql_defaults_file(db, directory):
    """The connection details in a 0600 options file, so the password never appears in the
    process list (as a --password argument would)."""
    options = db.get('OPTIONS') or {}
    lines = ['[client]', f'user={_option_value(db.get("USER") or "")}',
             f'password={_option_value(db.get("PASSWORD") or "")}',
             f'host={_option_value(db.get("HOST") or "localhost")}']
    if db.get('PORT'):
        lines.append(f'port={db["PORT"]}')
    ca = (options.get('ssl') or {}).get('ca')
    if ca:
        lines.append(f'ssl-ca={_option_value(ca)}')
    path = Path(directory) / 'client.cnf'
    path.touch(mode=0o600)
    path.write_text('\n'.join(lines) + '\n')
    return path


def mysqldump_command(db, defaults_path):
    return [
        _mysql_binary('mariadb-dump', 'mysqldump'), f'--defaults-extra-file={defaults_path}',
        '--single-transaction', '--quick', '--routines', '--triggers', '--hex-blob',
        # RDS doesn't give the app user the PROCESS privilege tablespace info needs.
        '--no-tablespaces', '--default-character-set=utf8mb4', db['NAME'],
    ]


# mysqldump can't read a trigger/routine/view another user owns without SHOW_ROUTINE (or the
# like): it writes this comment in its place and still exits 0, so the object is silently missing.
_SKIPPED_RE = re.compile(rb'^-- insufficient privileges to (SHOW CREATE \w+ .*)$', re.MULTILINE)


def _dump_mysql(db, dest, notes=None):
    with tempfile.TemporaryDirectory() as tmp:
        command = mysqldump_command(db, mysql_defaults_file(db, tmp))
        stderr_path = Path(tmp) / 'stderr.txt'
        tail = b''
        carry = b''  # the unfinished last line of the previous chunk, so a match isn't split
        skipped = []
        with open(stderr_path, 'wb') as stderr, gzip.open(dest, 'wb') as out:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr)
            for chunk in iter(lambda: process.stdout.read(1 << 16), b''):
                out.write(chunk)
                tail = (tail + chunk)[-512:]
                text = carry + chunk
                cut = text.rfind(b'\n') + 1
                skipped += _SKIPPED_RE.findall(text[:cut])
                carry = text[cut:][-4096:]
            skipped += _SKIPPED_RE.findall(carry)
            process.wait()
        error = stderr_path.read_text(errors='replace').strip()
        if process.returncode != 0:
            raise BackupError(f'mysqldump failed (exit {process.returncode}): {error[:500]}')
        if DUMP_DONE_MARKER not in tail:
            raise BackupError('mysqldump stopped before the end of the database (no "Dump completed" line).')
    if skipped and notes is not None:
        names = ', '.join(item.decode(errors='replace').strip() for item in skipped[:5])
        notes.append(f'{len(skipped)} trigger/routine/view definition(s) were left out because the database '
                     f'user cannot read them ({names}). Grant it SHOW_ROUTINE, or recreate them as that user.')
    return 'sql'


def _dump_sqlite(dest):
    # SQLite's backup waits forever for a write transaction on its own connection to end.
    if connection.in_atomic_block:
        raise BackupError('A backup cannot run inside a database transaction.')
    connection.ensure_connection()
    with tempfile.TemporaryDirectory() as tmp:
        copy_path = Path(tmp) / 'copy.sqlite3'
        target = sqlite3.connect(copy_path)
        try:
            connection.connection.backup(target)  # SQLite's online backup: a consistent copy
        finally:
            target.close()
        with open(copy_path, 'rb') as src, gzip.open(dest, 'wb') as out:
            shutil.copyfileobj(src, out)
    return 'sqlite3'


def dump_database(dest, notes=None):
    """Writes the default database to dest (gzipped) and returns its format: 'sql' or 'sqlite3'.
    Anything the dump had to leave out is appended to `notes`."""
    vendor = connection.vendor
    if vendor == 'mysql':
        return _dump_mysql(settings.DATABASES['default'], dest, notes)
    if vendor == 'sqlite':
        return _dump_sqlite(dest)
    raise BackupError(f'Backing up a {vendor} database is not supported.')


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


# --- Bucket work ----------------------------------------------------------------------------------

def _list(client, bucket, prefix):
    paginator = client.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        yield from page.get('Contents', [])


def _media_on_local_disk():
    backend = settings.STORAGES.get('default', {}).get('BACKEND', '')
    return backend.endswith('FileSystemStorage')


def copy_media(cfg, client):
    """Copies uploaded files not yet in the bucket (new or changed size). Returns (files, bytes)."""
    root = Path(settings.MEDIA_ROOT)
    if not _media_on_local_disk() or not root.is_dir():
        return 0, 0
    base = f'{cfg.prefix}media/'
    have = {obj['Key']: obj['Size'] for obj in _list(client, cfg.bucket, base)}
    files = copied = 0
    for path in sorted(p for p in root.rglob('*') if p.is_file()):
        key = base + path.relative_to(root).as_posix()
        size = path.stat().st_size
        if have.get(key) == size:
            continue
        client.upload_file(str(path), cfg.bucket, key, ExtraArgs={'ServerSideEncryption': 'AES256'})
        files += 1
        copied += size
    return files, copied


def backups_to_delete(objects, now, keep_days, keep_months):
    """From the database backups in the bucket, the keys past retention: older than keep_days,
    except the first backup of each of the last keep_months months."""
    local = [(timezone.localtime(o['LastModified']), o['Key']) for o in objects]
    first_of_month = {}
    for when, key in sorted(local):
        first_of_month.setdefault((when.year, when.month), key)
    today = timezone.localtime(now).date()
    oldest_month = (today.year * 12 + today.month - 1) - (keep_months - 1)
    keep_monthly = {key for (y, m), key in first_of_month.items() if y * 12 + m - 1 >= oldest_month}
    cutoff = now - timedelta(days=keep_days)
    return [key for when, key in local if when < cutoff and key not in keep_monthly]


def prune(cfg, client, now):
    old = backups_to_delete(list(_list(client, cfg.bucket, f'{cfg.prefix}db/')), now, cfg.keep_days, cfg.keep_months)
    for start in range(0, len(old), 1000):
        client.delete_objects(Bucket=cfg.bucket, Delete={'Objects': [{'Key': k} for k in old[start:start + 1000]]})
    return len(old)


def latest_db_backups(cfg, client, limit=20):
    objects = sorted(_list(client, cfg.bucket, f'{cfg.prefix}db/'), key=lambda o: o['LastModified'], reverse=True)
    return objects[:limit]


# --- Running a backup -----------------------------------------------------------------------------

def run_backup(run=None, cfg=None, client=None):
    """Does one backup and records it on `run` (a BackupRun; a manual one is created if None).
    Never raises: a failure is recorded, alerted, and returned on the run."""
    from .models import BackupRun

    cfg = cfg or BackupConfig.from_env()
    now = timezone.now()
    if run is None:
        run = BackupRun.objects.create(kind=BackupRun.Kind.MANUAL, started_at=now)
    try:
        if not cfg.enabled:
            raise BackupError('BACKUP_S3_BUCKET is not set, so there is nowhere to send backups.')
        client = client or s3_client(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / 'db.gz'
            notes = []
            fmt = dump_database(dump, notes)
            local = timezone.localtime(now)
            key = f'{cfg.prefix}db/{local:%Y/%m}/silverlake-{local:%Y%m%d-%H%M%S}.{fmt}.gz'
            run.db_sha256 = sha256_of(dump)
            run.db_bytes = dump.stat().st_size
            client.upload_file(str(dump), cfg.bucket, key, ExtraArgs={
                'ServerSideEncryption': 'AES256', 'Metadata': {'sha256': run.db_sha256, 'format': fmt},
            })
            run.db_key = key
        run.media_files_copied, run.media_bytes_copied = copy_media(cfg, client)
        run.old_backups_deleted = prune(cfg, client, now)
        run.status = BackupRun.Status.OK
        # A backup that worked but left something out is still kept; the note shows on the health card.
        run.error = ' '.join(notes)[:2000]
        if notes:
            logger.warning('Backup finished with gaps: %s', run.error)
    except Exception as exc:  # noqa: BLE001 - every failure must be recorded and alerted
        logger.exception('Backup failed')
        run.status = BackupRun.Status.FAILED
        run.error = f'{type(exc).__name__}: {exc}'[:2000]
        _alert_failure(run, traceback.format_exc())
    run.finished_at = timezone.now()
    run.save()
    return run


def _alert_failure(run, stack):
    from django.core.mail import mail_admins

    from notifications.models import NotificationEvent
    from notifications.services import notify

    from .models import ClientErrorReport

    message = f'The database backup failed (attempt {run.attempts}): {run.error[:300]}'
    for alert in (
        lambda: notify(NotificationEvent.BACKUP_FAILED, message, link_path='/admin/health'),
        lambda: mail_admins('SilverLake backup failed', f'{message}\n\nSee Admin > System Health.', fail_silently=True),
        lambda: ClientErrorReport.objects.create(
            source=ClientErrorReport.Source.SCHEDULER, message='Database backup failed', stack=stack[-5000:]),
    ):
        try:
            alert()
        except Exception:  # noqa: BLE001 - one broken alert channel mustn't stop the others
            logger.exception('Could not send a backup-failure alert')


def maybe_run_scheduled_backup(now=None, cfg=None, client=None):
    """Runs today's nightly backup if it's due. Safe to call from every worker every tick: only
    the worker that claims today's row runs it. Returns the run, or None if nothing ran."""
    from .models import BackupRun

    cfg = cfg or BackupConfig.from_env()
    if not cfg.enabled:
        return None
    now = now or timezone.now()
    local = timezone.localtime(now)
    if local.hour < cfg.hour:
        return None
    today = local.date()
    try:
        with transaction.atomic():
            run = BackupRun.objects.create(kind=BackupRun.Kind.SCHEDULED, scheduled_for=today, started_at=now)
    except IntegrityError:
        run = BackupRun.objects.get(scheduled_for=today)
        if run.status == BackupRun.Status.RUNNING and run.started_at < now - STUCK_AFTER:
            BackupRun.objects.filter(pk=run.pk, status=BackupRun.Status.RUNNING).update(
                status=BackupRun.Status.FAILED, finished_at=now, error='Interrupted (the server restarted mid-backup).')
            return None
        if not (run.status == BackupRun.Status.FAILED and run.attempts < MAX_ATTEMPTS
                and run.finished_at and run.finished_at < now - RETRY_AFTER):
            return None
        claimed = BackupRun.objects.filter(pk=run.pk, status=BackupRun.Status.FAILED, attempts=run.attempts).update(
            status=BackupRun.Status.RUNNING, attempts=run.attempts + 1, started_at=now, finished_at=None)
        if not claimed:
            return None  # another worker took the retry
        run.refresh_from_db()
    return run_backup(run, cfg=cfg, client=client)


def health():
    """For Admin > System Health."""
    from .models import BackupRun

    cfg = BackupConfig.from_env()
    if not cfg.enabled:
        return {'ok': False, 'detail': 'Not set up - set BACKUP_S3_BUCKET on the server. Nothing is backed up off the server.'}
    last_ok = BackupRun.objects.filter(status=BackupRun.Status.OK).first()
    last = BackupRun.objects.first()
    if last_ok is None:
        detail = 'No backup has succeeded yet.'
        if last and last.status == BackupRun.Status.FAILED:
            detail += f' Last attempt failed: {last.error[:200]}'
        return {'ok': False, 'detail': detail, 'location': cfg.location}
    age = timezone.now() - last_ok.finished_at
    hours = int(age.total_seconds() // 3600)
    size_mb = last_ok.db_bytes / (1024 * 1024)
    detail = f'Last backup {hours}h ago ({size_mb:.1f} MB)'
    if last_ok.error:
        detail += f'. Incomplete: {last_ok.error[:300]}'
    if last and last.status == BackupRun.Status.FAILED and last.started_at > last_ok.started_at:
        detail += f'; the latest attempt failed: {last.error[:200]}'
    return {'ok': age < timedelta(hours=26) and not last_ok.error, 'detail': detail, 'location': cfg.location,
            'last_backup_at': last_ok.finished_at}


def media_note():
    """What happens to uploads, for the health card."""
    return 'uploads copied too' if _media_on_local_disk() else 'uploads stay on S3 (turn on bucket versioning)'


def env_mysql_url_details(url):
    """Parses a mysql:// URL the way production settings do, for restore_backup --into."""
    import dj_database_url

    return dj_database_url.parse(url)


_DEFINER_RE = re.compile(rb'DEFINER=`[^`]*`@`[^`]*`\s*')


def strip_definer(line):
    """mysqldump writes `DEFINER=`user`@`host`` on every trigger, view and routine. Restoring
    those as another user needs SUPER/SET_ANY_DEFINER, which neither RDS nor the app user has,
    and the restore stops halfway. Without the clause they belong to whoever restores. Data rows
    (INSERT lines) are passed through untouched."""
    if line.startswith(b'INSERT INTO') or b'DEFINER=' not in line:
        return line
    return _DEFINER_RE.sub(b'', line)


def restore_mysql(sql_gz_path, db):
    """Pipes a gzipped SQL dump into a MySQL database with the mysql client."""
    with tempfile.TemporaryDirectory() as tmp:
        command = [_mysql_binary('mariadb', 'mysql'), f'--defaults-extra-file={mysql_defaults_file(db, tmp)}',
                   '--default-character-set=utf8mb4', db['NAME']]
        with gzip.open(sql_gz_path, 'rb') as dump:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                for line in dump:
                    process.stdin.write(strip_definer(line))
                process.stdin.close()
            except BrokenPipeError:
                pass
            error = process.stderr.read().decode(errors='replace').strip()
            process.wait()
        if process.returncode != 0:
            raise BackupError(f'mysql restore failed (exit {process.returncode}): {error[:500]}')


def decompress(gz_path, dest):
    with gzip.open(gz_path, 'rb') as src, open(dest, 'wb') as out:
        shutil.copyfileobj(src, out)
    os.chmod(dest, 0o600)
