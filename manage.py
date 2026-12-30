"""Server-side commands, for whoever runs the server. There is deliberately no web route for these.

  python manage.py reset-password you@example.com
  python manage.py turn-off-two-factor you@example.com
"""
import argparse
import secrets
import sys
import urllib.parse
from contextlib import closing

from werkzeug.security import generate_password_hash

import app
import database
import twofactor


def where():
    url = database.database_url()
    if not url: return f'SQLite file {app.DB}'
    parts = urllib.parse.urlsplit(url)
    return f'Postgres database {parts.path.lstrip("/")} on {parts.hostname}'  # never print the password


def active_account(c, email):
    row = c.execute('SELECT id,active FROM users WHERE username=?', (email.strip().lower(),)).fetchone()
    if row and row[1]: return row[0]
    admins = [u for (u,) in c.execute("SELECT username FROM users WHERE role='admin' AND active=1 ORDER BY username")]
    raise SystemExit(f'No active account for {email} in the {where()}.\n' + (f'Active admins: {", ".join(admins)}' if admins else
                     'It has no admin at all. Check the database settings, or open the site to create the first account.'))


def reset_password(email):
    """Returns (temporary password, whether a two-factor code is still needed)."""
    password = secrets.token_urlsafe(12)
    with closing(app.db()) as c, c:
        database.begin_write(c)
        user = active_account(c, email)
        c.execute('UPDATE users SET password_hash=?,must_change=1,version=version+1 WHERE id=?', (generate_password_hash(password), user))
        c.execute('DELETE FROM login_attempts')  # failed tries by network would otherwise still block the new password
        return password, twofactor.is_on(c, user)


def turn_off_two_factor(email):
    with closing(app.db()) as c, c:
        database.begin_write(c)
        user = active_account(c, email)
        if not twofactor.disable(c, user): raise SystemExit(f'Two-factor sign-in is not on for {email} in the {where()}.')
        c.execute('UPDATE users SET version=version+1 WHERE id=?', (user,))
        c.execute('DELETE FROM login_attempts')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Training Studio server commands')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('reset-password', help='give any account a new temporary password').add_argument('email')
    commands.add_parser('turn-off-two-factor', help='let someone who lost their phone sign in with only a password').add_argument('email')
    args = parser.parse_args(argv)
    if args.command == 'turn-off-two-factor':
        turn_off_two_factor(args.email)
        print(f'Updated the {where()}.\nTwo-factor sign-in is off for {args.email}. Every earlier session is signed out. Turn it on again under My account.')
        return
    password, code = reset_password(args.email)
    print(f'Updated the {where()}.\nTemporary password for {args.email}: {password}\nSign in with it, then choose your own. Every earlier session is signed out.')
    if code: print(f'Two-factor sign-in is still on. If the phone is lost too, run: python manage.py turn-off-two-factor {args.email}')


if __name__ == '__main__':
    sys.exit(main())
