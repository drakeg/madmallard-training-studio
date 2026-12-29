# Backup and restore

## What's in a backup

One ZIP file with procedures and all revisions, approvals, people, jobs, training records, due dates, branding, transcripts and AI choices. Recordings, rendered videos and step photos are included if you tick the box.

Left out on purpose: AI keys, email settings, password links, signed-in sessions and the login lockout list. AI keys and email settings already on the site stay as they are. On a new site, enter them again. Links sent before a restore stop working, so send those invitations again.

The file holds names, email addresses and password hashes. Store it somewhere private.

If you use [recording storage](deployment.md#recording-storage), a backup with recordings contains copies of the files and can be restored anywhere. A backup without them remembers where the files are, so audio still plays after a restore on a site connected to the same bucket. Restoring never deletes files from the bucket.

## Make a backup

Do it weekly in season and before every upgrade.

**With [recording storage](deployment.md#recording-storage) connected:** go to **Backup** and press **Save backup**. The file goes to your bucket, so recordings, videos and photos fit even on Vercel. A large library can take a few minutes. Saved backups are listed on the same page, where you can download or delete them. They are never deleted automatically, and they count toward your storage provider's limits. Download a copy regularly, because recordings and backups in one bucket would be lost together.

**Without it:** go to **Backup** and press **Download backup**.

On a hosted Vercel site without recording storage, downloads are limited to about 4 MB, so leave recordings, videos and photos out. Without them, the restored library keeps each transcript but not its audio, and procedures lose their step photos. If even that is too large, use your database provider's own backups. Neon offers point-in-time restore.

## Restore

1. Download a backup of the site as it is now, in case you change your mind.
2. Go to **Backup**, choose the backup, type `REPLACE` and press the button. With recording storage connected, first add a file from your computer with **Upload backup**.
3. Sign in with an account **from the backup**. Everyone is signed out.

Restoring replaces everything. It doesn't merge. If the file is damaged or has no active admin, the restore stops and nothing changes.

Backups in the bucket survive losing the database. Connect a new site to the same bucket and they appear on its Backup page.

Restored recordings go into the database. To put them back in the bucket, use **Move to the bucket** under **Recording storage**.

## Move to another server

This works between Docker and Vercel in either direction.

1. Download a backup from the old site.
2. Set up the new site and create a temporary admin account.
3. Restore the backup. The temporary account is replaced by your real ones.

A restore into a Vercel site without recording storage has the same limit of about 4 MB. For a larger move, connect recording storage, or run Training Studio on your computer with `DATABASE_URL` set to the hosted database and restore from there.
