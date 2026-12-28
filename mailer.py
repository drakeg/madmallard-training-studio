"""Optional outgoing email through any SMTP service. Settings live in the database; see Admin console, Email."""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

TIMEOUT = 12
FIELDS = ('host', 'port', 'username', 'password', 'sender', 'site_url', 'auto')


class MailError(ValueError):
    """Carries a message written for people."""


def load(c):
    row = c.execute(f'SELECT {",".join(FIELDS)} FROM mail_config WHERE id=1').fetchone()
    return dict(zip(FIELDS, row)) if row else None


def connect(config):
    context = ssl.create_default_context()
    if config['port'] == 465:
        server = smtplib.SMTP_SSL(config['host'], 465, timeout=TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(config['host'], config['port'], timeout=TIMEOUT)
    try:
        server.ehlo()
        if config['port'] != 465:
            if server.has_extn('starttls'):
                server.starttls(context=context); server.ehlo()
            elif config['password'] and config['host'] not in ('localhost', '127.0.0.1'):
                raise MailError('That mail server does not offer encryption, so the password was not sent. Try port 587 or 465.')
        if config['username']: server.login(config['username'], config['password'])
    except BaseException:
        server.close()
        raise
    return server


def send(config, name, messages):
    """Send [(address, subject, text)] from `name`. Returns the addresses the server refused.

    An empty list only signs in, which lets a caller spend the same time whether or not it has mail to send.
    """
    if not config: raise MailError('Email is not set up.')
    refused = []
    try:
        server = connect(config)
        try:
            for address, subject, text in messages:
                message = EmailMessage()
                message['From'], message['To'], message['Subject'] = formataddr((name, config['sender'])), address, subject
                message['Date'], message['Message-ID'] = formatdate(), make_msgid(domain=config['sender'].rsplit('@', 1)[1])
                message.set_content(text)
                try: server.send_message(message)
                except (smtplib.SMTPRecipientsRefused, smtplib.SMTPNotSupportedError, UnicodeError): refused.append(address)
        finally:
            try: server.quit()
            except (OSError, smtplib.SMTPException): pass
    except smtplib.SMTPAuthenticationError:
        raise MailError('The mail server rejected the user name or password.') from None
    except ssl.SSLError:
        raise MailError('A secure connection to the mail server failed. Check the server name and port.') from None
    except (OSError, smtplib.SMTPException, UnicodeError):
        raise MailError('The mail server could not be reached or refused the message. Check the server, port and sender address.') from None
    return refused
