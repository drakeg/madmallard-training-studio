# Administrator guide

## First-time setup

1. Open your new site and create the admin account. **Do this straight after installing**, because the first person to reach the page gets the account.
2. In **Branding**, set your campground name, color and logo.
3. Write or import a procedure, then approve it.
4. In **People**, add your staff.
5. If people do different work, add **Jobs**.
6. In **Backup**, download your first backup.

The Procedures page lists the steps you still have to do until they're finished.

## People and roles

| Role | Give it to |
|---|---|
| Staff | Anyone being trained |
| Editor | Shift leads who write procedures and follow up on training |
| Admin | You, and one other person you trust as a backup |

**Add someone.** Enter their name, email and role. You'll see a temporary password once. Pass it on in person or by phone. They must replace it when they first sign in, so sign-offs stay theirs alone. The site doesn't send email.

**Change role.** Takes effect at once. The person has to sign in again.

**Reset password.** Gives a new temporary password and signs them out everywhere.

**Deactivate.** Do this the day someone leaves. They lose access immediately and drop out of training records. Their sign-offs are kept and return if you reactivate them. Accounts can't be deleted, because that would remove training history.

You can't change your own role or deactivate yourself, so there is always at least one admin.

**Keep two admins.** If the only admin forgets their password, it can only be [reset from the server](deployment.md#reset-a-forgotten-password).

## Jobs

Without jobs, everyone gets every approved procedure. That suits a small team. Add jobs when people need different training:

1. Go to **Jobs** and add one, such as Front desk.
2. Tick its procedures and its people, then save. You can also tick jobs while adding a new person.

- **A procedure that isn't ticked for any job goes to everyone.** The Jobs page lists these. Leave fire safety and similar basics there.
- A person can have several jobs. Someone with none gets only what is for everyone.
- **My training**, training records and the CSV file cover only what applies to each person. Staff can't open procedures from other jobs. Editors and admins can open everything, but only sign off their own.
- Changing jobs never deletes a sign-off. It counts again if the procedure is reassigned.
- Deleting a job sends procedures that had only that job to everyone. You're shown which ones first.

## Branding

Set the organization name, portal name, main color, logo and favicon (the small icon in the browser tab). The color must be dark enough for white text to be readable on it. Images can be PNG, JPEG or WebP: up to 512 KB for the logo and 128 KB for the favicon.

Branding changes the site right away. Procedures already approved keep the look they had. See [If your branding changes](exports-and-video.md#if-your-branding-changes).

## AI settings

AI is optional. See [Set up AI](recordings-and-ai.md#set-up-ai-admins).

## Recording storage

Shows whether recordings go to a storage bucket or the database, and checks the connection. See [Recording storage](deployment.md#recording-storage).

## The admin console

**Workspace activity** shows storage used, and waiting or failed jobs. A growing queue with the worker "Not running" means the [background worker](deployment.md#background-worker) needs starting.

## Security

- Five wrong passwords from one network, or 20 for one account, lock sign-in for 15 minutes. Resetting a person's password clears their account lock.
- Passwords are stored as one-way hashes. Nobody can read them, including you.
- Use HTTPS for any site reached over the internet. Vercel does this for you.
- Don't put guest details, card numbers or alarm codes in procedures. Staff can read every procedure that applies to them.

## Routine

| When | What |
|---|---|
| Weekly in season | Download a backup. Look at training records for "To do" and "Updated" |
| When someone starts or leaves | Add or deactivate their account |
| Start of season | Reread every procedure and archive what you no longer do |
| Before an upgrade | Download a backup |
