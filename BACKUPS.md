# Backups

Every night at 2 am (Kenya time) the app copies SilverLake's database to a separate S3 bucket.
If uploaded photos and documents are kept on the server's own disk, it copies any new ones too.
If a backup fails it tries again an hour later (three tries a night), notifies superadmins,
emails `ADMIN_ERROR_EMAIL`, and shows red on **Admin > System Health**.

| What | How | Kept |
| --- | --- | --- |
| Database (MySQL on RDS) | `mysqldump --single-transaction`, gzipped, encrypted in S3 (SSE-S3) | every night for 30 days, then the first backup of each month for 12 months |
| Uploads on the server's disk | each new or changed file copied once | not deleted |
| Uploads on S3 (`AWS_STORAGE_BUCKET_NAME` set) | left to S3: turn on versioning on that bucket | per that bucket's rules |

Secrets stored encrypted in the database (the Daraja keys, the KRA eTIMS key) stay encrypted in
the backup. To use them after a restore you need the same `FIELD_ENCRYPTION_KEY`, so keep a
copy of it somewhere safe **outside** the server, such as a password manager. It is never put
in a backup.

The code is in `core/backups.py`. Run history is in the `BackupRun` table.

## One-time setup

1. **Create the bucket.** In the AWS console go to S3 > Create bucket, for example
   `silverlake-backups-<something unique>`, in the same region as the server. Keep
   **Block all public access** on, and turn on **Default encryption (SSE-S3)**.
2. **Add a safety-net lifecycle rule** (Management > Create lifecycle rule): expire objects
   under `silverlake/db/` after 400 days. The app deletes old backups itself; this rule only
   catches anything it misses.
3. **Create an access key that can only touch this bucket.** IAM > Users > Create user
   `silverlake-backups`, then attach this inline policy, with your bucket name:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::BUCKET"},
       {"Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
        "Resource": "arn:aws:s3:::BUCKET/silverlake/*"}
     ]
   }
   ```

   Then go to Security credentials > Create access key (choose "Application running outside AWS").
4. **Add to `~/silverlake.env` on the server:**

   ```
   BACKUP_S3_BUCKET=silverlake-backups-...
   BACKUP_S3_REGION=eu-west-1
   BACKUP_AWS_ACCESS_KEY_ID=AKIA...
   BACKUP_AWS_SECRET_ACCESS_KEY=...
   ```

   Optional: `BACKUP_S3_PREFIX` (default `silverlake/`), `BACKUP_HOUR` (2), `BACKUP_KEEP_DAYS`
   (30), `BACKUP_KEEP_MONTHS` (12), and `BACKUP_S3_ENDPOINT_URL` for a non-AWS S3 service.
5. **Restart the container** to load the new settings: redeploy, or on the server run
   `docker restart silverlake-api`.
6. **Run the first backup now and check it:**

   ```
   docker exec silverlake-api python manage.py backup_now
   docker exec silverlake-api python manage.py restore_backup --list
   ```

   **Admin > System Health > Backups** should now be green.
7. **Also turn on RDS automated backups** (RDS > the database > Modify > Backup retention:
   7 days). These are point-in-time snapshots inside AWS. They complement the app's backups;
   they don't replace them, because they're lost if the RDS instance or the AWS account goes.

## Restoring

Restore into a **new, empty database** first, check it, then switch the site over. The command
refuses to write into the live database unless you add `--replace-live-database`.

1. **Find the backup:** `docker exec silverlake-api python manage.py restore_backup --list`
2. **Create an empty database** on the RDS instance, for example `silverlake_restore`.
3. **Load the backup into it.** The command checks the backup's checksum first:

   ```
   docker exec -it silverlake-api python manage.py restore_backup --latest \
       --into mysql://USER:PASSWORD@RDS-HOST:3306/silverlake_restore
   ```

   Use `--key silverlake/db/2026/12/silverlake-20261229-020012.sql.gz` instead of `--latest`
   for an older backup.
4. **Check it:** recent bookings and payments are there, and an admin can log in. For example,
   point a second container at it with `DATABASE_URL=.../silverlake_restore`.
5. **Switch over:** set `DATABASE_URL` in `~/silverlake.env` to the restored database and
   restart the container. Alternatively, load the backup straight into the live database with
   `--replace-live-database`, but only when the site is down anyway.
6. **Restore uploads,** if they were on the server's disk:
   `aws s3 sync s3://BUCKET/silverlake/media/ /home/ubuntu/media/`

To inspect a backup without restoring it, `--to-file /tmp/backup.sql` saves it decompressed.

A restore drops the `DEFINER=` clause that mysqldump writes on triggers, views and routines,
so they're recreated under the user doing the restore. (RDS doesn't give any user the
SUPER/SET_ANY_DEFINER privilege a restore would otherwise need, so it would stop halfway.) Data
rows are never changed.

If the health card says a backup is **Incomplete**, the database user couldn't read a trigger,
view or routine that another user created, so mysqldump left it out. The tables are all still
in the backup. Fix it with `GRANT SHOW_ROUTINE ON *.* TO 'APP_USER'@'%';`, run as the RDS
master user. The app creates none of these itself, so this only happens if someone adds one
by hand.

## Practise once a quarter

A backup that has never been restored is a guess. Every three months, do steps 1–4 above into
a throwaway database, check the latest booking is there, then drop that database.
