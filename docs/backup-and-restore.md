# Backup and restore

## What's in a backup

One ZIP file with procedures and all revisions, approvals, people, jobs, training records, branding, transcripts and AI choices. Recordings and rendered videos are included if you tick the box.

Left out on purpose: AI keys, signed-in sessions and the login lockout list. Enter AI keys again after a restore.

The file holds names, email addresses and password hashes. Store it somewhere private.

If you use [recording storage](deployment.md#recording-storage), a backup with recordings contains copies of the files and can be restored anywhere. A backup without them remembers where the files are, so audio still plays after a restore on a site connected to the same bucket. Restoring never deletes files from the bucket.

## Make a backup

Go to **Backup** and press **Download backup**. Do it weekly in season and before every upgrade.

On a hosted Vercel site, downloads are limited to about 4 MB, so leave recordings and videos out. Without them, the restored library keeps each transcript but not its audio. If even that is too large, use your database provider's own backups. Neon offers point-in-time restore.

## Restore

1. Download a backup of the site as it is now, in case you change your mind.
2. Go to **Backup**, choose the file, type `REPLACE` and press the button.
3. Sign in with an account **from the backup**. Everyone is signed out.

Restoring replaces everything. It doesn't merge. If the file is damaged or has no active admin, the restore stops and nothing changes.

## Move to another server

This works between Docker and Vercel in either direction.

1. Download a backup from the old site.
2. Set up the new site and create a temporary admin account.
3. Restore the backup. The temporary account is replaced by your real ones.

A restore into a Vercel site has the same limit of about 4 MB. For a larger move, run Training Studio on your computer with `DATABASE_URL` set to the hosted database and restore from there.
