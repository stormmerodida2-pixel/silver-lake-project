"""Off-server backups (core.backups and its commands). Imported by core/tests.py so CI's
`manage.py test core.tests` runs these. S3 is faked; mysqldump is a fake script on PATH, so the
real subprocess handling runs."""
import gzip
import io
import os
import sqlite3
import stat
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core import backups
from core.models import BackupRun, ClientErrorReport, CorporateAccount
from notifications.models import Notification

CFG = backups.BackupConfig(bucket='silverlake-backups', prefix='silverlake/')


class FakeS3:
    def __init__(self, fail_upload=False):
        self.objects = {}  # key -> dict(body, size, meta, modified)
        self.fail_upload = fail_upload

    def upload_file(self, filename, bucket, key, ExtraArgs=None):
        if self.fail_upload:
            raise OSError('Access Denied')
        body = Path(filename).read_bytes()
        self.objects[key] = {'body': body, 'size': len(body), 'meta': (ExtraArgs or {}).get('Metadata', {}),
                             'extra': ExtraArgs or {}, 'modified': timezone.now()}

    def get_paginator(self, name):
        fake = self

        class Paginator:
            def paginate(self, Bucket, Prefix):
                yield {'Contents': [{'Key': k, 'Size': o['size'], 'LastModified': o['modified']}
                                    for k, o in sorted(fake.objects.items()) if k.startswith(Prefix)]}
        return Paginator()

    def delete_objects(self, Bucket, Delete):
        for item in Delete['Objects']:
            self.objects.pop(item['Key'], None)

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key]['body'])

    def head_object(self, Bucket, Key):
        return {'Metadata': self.objects[Key]['meta']}


class BackupRunTests(TransactionTestCase):
    """TransactionTestCase: a backup runs outside any transaction, as it does on the server."""

    def test_refuses_to_run_inside_a_transaction_instead_of_hanging(self):
        from django.db import transaction

        with transaction.atomic():
            with self.assertRaisesRegex(backups.BackupError, 'inside a database transaction'):
                backups.dump_database(Path(tempfile.mkdtemp()) / 'x.gz')

    def test_sqlite_backup_is_a_complete_working_copy(self):
        CorporateAccount.objects.create(name='Lake Basin Authority')
        s3 = FakeS3()
        run = backups.run_backup(cfg=CFG, client=s3)
        self.assertEqual(run.status, 'ok', run.error)
        self.assertRegex(run.db_key, r'^silverlake/db/\d{4}/\d{2}/silverlake-\d{8}-\d{6}\.sqlite3\.gz$')
        stored = s3.objects[run.db_key]
        self.assertEqual(stored['extra']['ServerSideEncryption'], 'AES256')
        self.assertEqual(stored['meta']['sha256'], run.db_sha256)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / 'restored.sqlite3'
            copy.write_bytes(gzip.decompress(stored['body']))
            names = sqlite3.connect(copy).execute('SELECT name FROM core_corporateaccount').fetchall()
        self.assertEqual(names, [('Lake Basin Authority',)])

    def test_not_configured_fails_loudly(self):
        run = backups.run_backup(cfg=backups.BackupConfig())
        self.assertEqual(run.status, 'failed')
        self.assertIn('BACKUP_S3_BUCKET', run.error)
        self.assertTrue(Notification.objects.filter(event='backup_failed').exists())
        self.assertTrue(ClientErrorReport.objects.filter(message='Database backup failed').exists())

    def test_upload_failure_is_recorded_and_alerted(self):
        run = backups.run_backup(cfg=CFG, client=FakeS3(fail_upload=True))
        self.assertEqual(run.status, 'failed')
        self.assertIn('Access Denied', run.error)
        note = Notification.objects.get(event='backup_failed')
        self.assertIsNone(note.organization)  # platform-wide: SilverLake's own admins
        self.assertEqual(note.link_path, '/admin/health')

    def test_backup_now_command(self):
        with patch('core.backups.BackupConfig.from_env', return_value=CFG), \
                patch('core.backups.s3_client', return_value=FakeS3()):
            out = io.StringIO()
            call_command('backup_now', stdout=out)
        self.assertIn('Backed up the database to silverlake/db/', out.getvalue())
        with patch('core.backups.BackupConfig.from_env', return_value=backups.BackupConfig()):
            with self.assertRaises(CommandError):
                call_command('backup_now', stdout=io.StringIO())


class ScheduleTests(TransactionTestCase):
    def at(self, hour, day=10):
        return timezone.make_aware(datetime(2026, 12, day, hour, 15))

    def test_runs_once_a_day_after_the_backup_hour(self):
        s3 = FakeS3()
        self.assertIsNone(backups.maybe_run_scheduled_backup(self.at(1), cfg=CFG, client=s3))
        run = backups.maybe_run_scheduled_backup(self.at(2), cfg=CFG, client=s3)
        self.assertEqual((run.status, run.kind, run.scheduled_for.isoformat()), ('ok', 'scheduled', '2026-12-10'))
        self.assertIsNone(backups.maybe_run_scheduled_backup(self.at(3), cfg=CFG, client=s3))
        self.assertEqual(backups.maybe_run_scheduled_backup(self.at(2, day=11), cfg=CFG, client=s3).status, 'ok')
        self.assertEqual(BackupRun.objects.count(), 2)

    def test_nothing_runs_when_not_configured(self):
        self.assertIsNone(backups.maybe_run_scheduled_backup(self.at(3), cfg=backups.BackupConfig()))
        self.assertFalse(BackupRun.objects.exists())

    def test_a_failed_night_retries_an_hour_later_up_to_three_times(self):
        broken = FakeS3(fail_upload=True)
        with patch('core.backups.timezone.now', return_value=self.at(2)):
            first = backups.maybe_run_scheduled_backup(self.at(2), cfg=CFG, client=broken)
        self.assertEqual((first.status, first.attempts), ('failed', 1))
        self.assertIsNone(backups.maybe_run_scheduled_backup(self.at(2) + timedelta(minutes=30), cfg=CFG, client=broken))
        for attempt, hour in ((2, 4), (3, 6)):
            with patch('core.backups.timezone.now', return_value=self.at(hour)):
                run = backups.maybe_run_scheduled_backup(self.at(hour), cfg=CFG, client=broken)
            self.assertEqual((run.status, run.attempts), ('failed', attempt))
        self.assertIsNone(backups.maybe_run_scheduled_backup(self.at(9), cfg=CFG, client=FakeS3()))  # gave up for today
        self.assertEqual(Notification.objects.filter(event='backup_failed').count(), 3)

    def test_a_backup_cut_off_by_a_restart_is_marked_failed_then_retried(self):
        BackupRun.objects.create(scheduled_for=self.at(2).date(), started_at=self.at(2))
        self.assertIsNone(backups.maybe_run_scheduled_backup(self.at(5), cfg=CFG, client=FakeS3()))
        stuck = BackupRun.objects.get()
        self.assertEqual(stuck.status, 'failed')
        self.assertIn('Interrupted', stuck.error)
        self.assertEqual(backups.maybe_run_scheduled_backup(self.at(7), cfg=CFG, client=FakeS3()).status, 'ok')

    def test_scheduler_skips_backup_commands(self):
        from payments import scheduler

        with patch('payments.scheduler.sys.argv', ['manage.py', 'restore_backup']):
            self.assertFalse(scheduler._should_run())


class RetentionTests(TestCase):
    def test_keeps_30_days_and_the_first_backup_of_each_month_for_a_year(self):
        now = timezone.make_aware(datetime(2026, 12, 29, 3, 0))
        objects = [{'Key': f'db/{d:%Y%m%d}', 'LastModified': d}
                   for d in (now - timedelta(days=n) for n in range(0, 500))]
        delete = set(backups.backups_to_delete(objects, now, keep_days=30, keep_months=12))
        kept = sorted(o['Key'] for o in objects if o['Key'] not in delete)
        recent = [k for k in kept if k >= f'db/{now - timedelta(days=30):%Y%m%d}']
        monthly = sorted(set(kept) - set(recent))
        self.assertEqual(len(recent), 31)
        self.assertEqual(monthly, [f'db/2026{m:02d}01' for m in range(1, 12)])  # Jan..Nov 1st; Dec 1st is within 30 days

    def test_prune_deletes_only_expired_backups(self):
        s3 = FakeS3()
        now = timezone.now()
        for days in (1, 45, 46):
            s3.objects[f'silverlake/db/{days}'] = {'body': b'', 'size': 0, 'meta': {}, 'extra': {},
                                                   'modified': now - timedelta(days=days)}
        s3.objects['silverlake/media/photo.jpg'] = {'body': b'x', 'size': 1, 'meta': {}, 'extra': {},
                                                    'modified': now - timedelta(days=400)}
        backups.prune(CFG, s3, now)
        self.assertIn('silverlake/db/1', s3.objects)
        self.assertIn('silverlake/media/photo.jpg', s3.objects)  # uploads are never pruned
        self.assertEqual(len([k for k in s3.objects if k.startswith('silverlake/db/')]), 2)  # one of 45/46 kept as its month's first


class MediaCopyTests(TestCase):
    def test_copies_new_and_changed_uploads_only(self):
        with tempfile.TemporaryDirectory() as media:
            (Path(media) / 'fleet').mkdir()
            (Path(media) / 'fleet' / 'prado.jpg').write_bytes(b'12345')
            (Path(media) / 'drivers.png').write_bytes(b'abc')
            s3 = FakeS3()
            with override_settings(MEDIA_ROOT=media):
                self.assertEqual(backups.copy_media(CFG, s3), (2, 8))
                self.assertEqual(backups.copy_media(CFG, s3), (0, 0))
                (Path(media) / 'drivers.png').write_bytes(b'abcd')
                self.assertEqual(backups.copy_media(CFG, s3), (1, 4))
        self.assertIn('silverlake/media/fleet/prado.jpg', s3.objects)

    def test_uploads_on_s3_are_left_to_s3(self):
        storages = {'default': {'BACKEND': 'storages.backends.s3.S3Storage'},
                    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
        with override_settings(STORAGES=storages):
            self.assertEqual(backups.copy_media(CFG, FakeS3()), (0, 0))


DB = {'NAME': 'silverlake', 'USER': 'app', 'PASSWORD': 's3cr3t;pw', 'HOST': 'db.example.rds.amazonaws.com',
      'PORT': 3306, 'OPTIONS': {'ssl': {'ca': '/app/global-bundle.pem'}}}


class MysqlDumpTests(TestCase):
    def fake_dump(self, tmp, script):
        path = Path(tmp) / 'mysqldump'
        path.write_text('#!/bin/sh\n' + script)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return patch.dict(os.environ, {'PATH': f'{tmp}:{os.environ["PATH"]}'})

    def test_password_goes_in_a_private_options_file_not_the_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            cnf = backups.mysql_defaults_file(DB, tmp)
            self.assertEqual(stat.S_IMODE(cnf.stat().st_mode), 0o600)
            text = cnf.read_text()
            with self.fake_dump(tmp, 'exit 0'):
                command = backups.mysqldump_command(DB, cnf)
        self.assertIn('password="s3cr3t;pw"', text)
        self.assertIn('ssl-ca="/app/global-bundle.pem"', text)
        self.assertNotIn('s3cr3t', ' '.join(command))
        self.assertIn('--single-transaction', command)
        self.assertEqual(command[-1], 'silverlake')

    def test_awkward_passwords_are_quoted_so_the_client_reads_them_whole(self):
        # Checked against a real MariaDB 11.8 client: unquoted, `#` starts a comment and the
        # login fails; quoted with \\ and \" escaped, every one of these characters works.
        db = {**DB, 'PASSWORD': 'a"b\\c#d \'e;f=g'}
        with tempfile.TemporaryDirectory() as tmp:
            text = backups.mysql_defaults_file(db, tmp).read_text()
        self.assertIn('password="a\\"b\\\\c#d \'e;f=g"', text)

    def test_restore_drops_definer_clauses_but_never_touches_data(self):
        # What mysqldump 11.8 writes for a trigger and a function, and a data row that happens to
        # contain the same text.
        self.assertEqual(
            backups.strip_definer(b'/*!50017 DEFINER=`root`@`%`*/ /*!50003 TRIGGER car_ai AFTER INSERT ON `car`\n'),
            b'/*!50017 */ /*!50003 TRIGGER car_ai AFTER INSERT ON `car`\n',
        )
        self.assertEqual(
            backups.strip_definer(b'CREATE DEFINER=`admin`@`10.0.%` FUNCTION `kes`(x decimal(10,2))\n'),
            b'CREATE FUNCTION `kes`(x decimal(10,2))\n',
        )
        row = b"INSERT INTO `note` VALUES (1,'DEFINER=`root`@`%` is fine here');\n"
        self.assertEqual(backups.strip_definer(row), row)

    def test_streams_the_dump_into_a_gzip_file(self):
        with tempfile.TemporaryDirectory() as tmp, self.fake_dump(
                tmp, 'echo "CREATE TABLE t (id int);"\necho "-- Dump completed on 2026-12-29"\n'):
            dest = Path(tmp) / 'out.gz'
            self.assertEqual(backups._dump_mysql(DB, dest), 'sql')
            self.assertIn(b'CREATE TABLE t', gzip.decompress(dest.read_bytes()))

    def test_objects_the_user_cannot_read_are_reported_not_silently_lost(self):
        # Real MariaDB 11.8 output for a function owned by another user: a comment, and exit 0.
        script = ('echo "CREATE TABLE t (id int);"\n'
                  'echo "-- insufficient privileges to SHOW CREATE FUNCTION \\`kes\\`"\n'
                  'echo "-- Dump completed on 2026-12-29"\n')
        with tempfile.TemporaryDirectory() as tmp, self.fake_dump(tmp, script):
            notes = []
            self.assertEqual(backups._dump_mysql(DB, Path(tmp) / 'out.gz', notes), 'sql')
        self.assertEqual(len(notes), 1)
        self.assertIn('SHOW CREATE FUNCTION `kes`', notes[0])
        self.assertIn('SHOW_ROUTINE', notes[0])

    def test_a_failed_or_cut_off_dump_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.fake_dump(tmp, 'echo "Access denied for user app" >&2\nexit 2\n'):
                with self.assertRaisesRegex(backups.BackupError, 'exit 2.*Access denied'):
                    backups._dump_mysql(DB, Path(tmp) / 'a.gz')
            with self.fake_dump(tmp, 'echo "CREATE TABLE t (id int);"\n'):
                with self.assertRaisesRegex(backups.BackupError, 'Dump completed'):
                    backups._dump_mysql(DB, Path(tmp) / 'b.gz')


class RestoreCommandTests(TransactionTestCase):
    def setUp(self):
        self.s3 = FakeS3()
        backups.run_backup(cfg=CFG, client=self.s3)
        self.patches = [patch('core.backups.BackupConfig.from_env', return_value=CFG),
                        patch('core.backups.s3_client', return_value=self.s3)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_lists_and_downloads_the_latest_backup(self):
        out = io.StringIO()
        call_command('restore_backup', '--list', stdout=out)
        self.assertIn('silverlake/db/', out.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'copy.sqlite3'
            call_command('restore_backup', '--latest', '--to-file', str(target), stdout=out)
            self.assertIn('Checksum OK', out.getvalue())
            self.assertTrue(sqlite3.connect(target).execute('SELECT count(*) FROM django_migrations').fetchone()[0] > 0)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_a_damaged_download_is_refused(self):
        key = next(iter(self.s3.objects))
        self.s3.objects[key]['body'] += b'corrupt'
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(CommandError, 'damaged'):
            call_command('restore_backup', '--latest', '--to-file', str(Path(tmp) / 'x'), stdout=io.StringIO())

    def test_never_overwrites_the_live_database_by_accident(self):
        key = 'silverlake/db/2026/12/silverlake-20261229-020000.sql.gz'
        self.s3.objects[key] = {'body': gzip.compress(b'-- Dump completed'), 'size': 1, 'meta': {},
                                'extra': {}, 'modified': timezone.now() + timedelta(minutes=1)}
        live = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': 'silverlake', 'HOST': 'db.example.com'}}
        with patch('core.management.commands.restore_backup.settings.DATABASES', live), \
                patch('core.backups.restore_mysql') as restore:
            with self.assertRaisesRegex(CommandError, 'live database'):
                call_command('restore_backup', '--latest', '--into', 'mysql://u:p@db.example.com:3306/silverlake',
                             '--yes', stdout=io.StringIO())
            restore.assert_not_called()
            call_command('restore_backup', '--latest', '--into', 'mysql://u:p@db.example.com:3306/silverlake_restore_test',
                         '--yes', stdout=io.StringIO())
            restore.assert_called_once()


class BackupHealthTests(TransactionTestCase):
    def test_health_card(self):
        with patch('core.backups.BackupConfig.from_env', return_value=backups.BackupConfig()):
            self.assertFalse(backups.health()['ok'])
        with patch('core.backups.BackupConfig.from_env', return_value=CFG):
            self.assertFalse(backups.health()['ok'])  # configured, nothing done yet
            backups.run_backup(cfg=CFG, client=FakeS3())
            card = backups.health()
            self.assertTrue(card['ok'])
            self.assertIn('Last backup 0h ago', card['detail'])
            BackupRun.objects.update(finished_at=timezone.now() - timedelta(hours=30))
            self.assertFalse(backups.health()['ok'])  # a missed night shows as a problem

    def test_a_backup_with_gaps_is_kept_but_flagged(self):
        def dump_with_gap(dest, notes=None):
            dest.write_bytes(gzip.compress(b'-- dump'))
            notes.append('1 trigger/routine/view definition(s) were left out')
            return 'sql'

        with patch('core.backups.BackupConfig.from_env', return_value=CFG), \
                patch('core.backups.dump_database', side_effect=dump_with_gap):
            run = backups.run_backup(cfg=CFG, client=FakeS3())
            card = backups.health()
        self.assertEqual(run.status, BackupRun.Status.OK)
        self.assertTrue(run.db_key)
        self.assertFalse(card['ok'])
        self.assertIn('Incomplete: 1 trigger/routine/view', card['detail'])
