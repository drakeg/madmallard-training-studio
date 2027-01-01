# Administrator guide

## First-time setup

1. Open your new site and create the admin account. **Do this straight after installing**, because the first person to reach the page gets the account.
2. In **Branding**, set your campground name, color and logo.
3. Write or import a procedure, then approve it.
4. In **People**, add your staff.
5. If people do different work, add **Jobs**.
6. In **Backup**, make your first backup. With recording storage connected, turn on automatic backups too.
7. In **My account**, set up two-factor sign-in.

The Procedures page lists the steps you still have to do until they're finished.

## People and roles

| Role | Give it to |
|---|---|
| Staff | Anyone being trained |
| Editor | Shift leads who write procedures and follow up on training |
| Admin | You, and one other person you trust as a backup |

**Add someone.** Enter their name, email and role. If [email is connected](deployment.md#email), they get a link to choose their own password. Otherwise you'll see a temporary password once. Pass it on in person or by phone. They must replace it when they first sign in, so sign-offs stay theirs alone.

**Change role.** Takes effect at once. The person has to sign in again.

**Email a password link** or **Send invitation again.** Sends a new link that works for 7 days and cancels earlier ones. Needs email.

**Reset password**, called **Set a temporary password** when email is connected. Gives a new temporary password and signs them out everywhere.

**Deactivate.** Do this the day someone leaves. They lose access immediately and drop out of training records. Their sign-offs are kept and return if you reactivate them. Accounts can't be deleted, because that would remove training history.

You can't change your own role or deactivate yourself, so there is always at least one admin.

**Keep two admins.** If the only admin forgets their password, it can only be [reset from the server](deployment.md#reset-a-forgotten-password).

## Two-factor sign-in

For admin accounts, and optional unless you [require it](#require-it-for-every-admin). After the password you also enter a code from your phone, so a stolen password isn't enough to get in. It needs no email, text messages or paid service.

1. Go to **My account → Two-factor sign-in** and enter your password.
2. Scan the QR code with an authenticator app, such as Google Authenticator, Microsoft Authenticator or 1Password.
3. Enter the 6-digit code from the app. You're signed out on your other devices.
4. Save the ten recovery codes somewhere other than that phone. Each one signs you in once.

**New phone.** Turn it off before you switch, then set it up again on the new one.

**Lost phone.** Sign in with a recovery code, then use a second one to turn it off. Or have another admin press **Turn off two-factor** next to your name in People. If you're the only admin, it can be [turned off from the server](deployment.md#turn-off-two-factor-sign-in).

Resetting someone's password doesn't turn it off. Before you turn it off for someone, make sure the request really comes from them. People shows who has it on, and the admin console counts the admins who do. Someone who stops being an admin keeps it until they turn it off.

### Require it for every admin

Set it up on your own account, then go to **People** and press **Require it for every admin**. Admins without it, including anyone you make an admin later, have to set it up before they can open anything except My account. This applies from their next click, so tell them first. Staff and editors aren't affected.

People shows which admins haven't set it up yet. Until they do, their password alone is still enough to start the setup, so follow up with them. While it's required, moving to a new phone means disconnecting the old app and setting up the new one right away.

Restoring a backup doesn't change this rule.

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

## Due dates and reminders

Set how many days staff have on each [procedure's page](writing-procedures.md#set-a-due-date-admins). With email connected, editors and admins can send reminders from Training records. Automatic reminders go to people whose training is late or due within two days, at most every three days. Turn them on under **Email**. On Vercel nothing else is needed. Elsewhere they need the [background worker](deployment.md#background-worker) or [another scheduler](deployment.md#daily-tasks). If they can't be sent, the Email page and the admin console say why.

## Email

Optional. Sends invitations, password links, reminders and backup warnings from your own mail account. See [Email](deployment.md#email).

## AI settings

AI is optional. See [Set up AI](recordings-and-ai.md#set-up-ai-admins).

## Recording storage

Shows whether recordings go to a storage bucket or the database, and checks the connection. It also moves older recordings from the database to the bucket. See [Recording storage](deployment.md#recording-storage).

## The admin console

**Workspace activity** shows storage used, and waiting or failed jobs. A growing queue with the worker "Not running" means the [background worker](deployment.md#background-worker) needs starting.

## Security

- Five wrong passwords from one network, or 20 for one account, lock sign-in for 15 minutes. Resetting a person's password clears their account lock.
- Email links work once, expire, and stop working when a newer one is sent or the account is deactivated. Only a scrambled copy is stored. The email account's own password is stored readable in your database, so use an app password or an account made for this.
- Five wrong two-factor codes lock code entry for that account for 15 minutes. The key shared with the authenticator app is stored readable in your database, because the site needs it to check codes. Recovery codes are stored only as hashes.
- Passwords for signing in are stored as one-way hashes. Nobody can read them, including you.
- Use HTTPS for any site reached over the internet. Vercel does this for you.
- Don't put guest details, card numbers or alarm codes in procedures. Staff can read every procedure that applies to them.

## Routine

| When | What |
|---|---|
| Weekly in season | Make a backup, or check that the automatic one ran. Look at training records for overdue and "Updated" |
| When someone starts or leaves | Add or deactivate their account |
| Start of season | Reread every procedure and archive what you no longer do |
| Before an upgrade | Download a backup |
