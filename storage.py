"""Optional S3-compatible object storage for recordings and backups (Cloudflare R2, AWS S3, Backblaze B2, MinIO).

Browsers upload and download with short-lived signed links, so large files never pass through the web
server or Vercel's request limit. The bucket stays private. Without the S3_* settings, recordings are
kept in the database.
"""
import base64
import hashlib
import hmac
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree
from xml.sax.saxutils import escape

SETTINGS = ('S3_ENDPOINT', 'S3_BUCKET', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY')
TIMEOUT = 20


class StorageError(ValueError):
    """Carries a message written for people. `code` is the HTTP status, or None when unreachable."""
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def missing():
    """Names of unset settings: all of them when storage is off, some when it is half configured."""
    return [name for name in SETTINGS if not os.getenv(name, '').strip()]


def configured():
    return not missing()


def bucket():
    return os.getenv('S3_BUCKET', '').strip()


def sign(method, key='', expires=300, headers=None, query=None, now=None):
    """Return a signed URL (AWS Signature Version 4). `headers` must be sent exactly as signed."""
    if not configured():
        raise StorageError('Recording storage is not set up on this server.')
    endpoint, name, access, secret = (os.environ[s].strip() for s in SETTINGS)
    region = os.getenv('S3_REGION', '').strip() or 'auto'
    url = urllib.parse.urlsplit(endpoint.rstrip('/') if '://' in endpoint else 'https://' + endpoint.rstrip('/'))
    path = urllib.parse.quote(f'{url.path}/{name}' + (f'/{key}' if key else ''), safe='/~')
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now))
    scope = f'{stamp[:8]}/{region}/s3/aws4_request'
    signed = {'host': url.netloc, **{k.lower(): str(v) for k, v in (headers or {}).items()}}
    names = ';'.join(sorted(signed))
    params = {**(query or {}), 'X-Amz-Algorithm': 'AWS4-HMAC-SHA256', 'X-Amz-Credential': f'{access}/{scope}',
              'X-Amz-Date': stamp, 'X-Amz-Expires': str(expires), 'X-Amz-SignedHeaders': names}
    quote = lambda v: urllib.parse.quote(v, safe='~')
    encoded = '&'.join(f'{quote(k)}={quote(v)}' for k, v in sorted(params.items()))
    request = '\n'.join([method, path, encoded, *(f'{k}:{signed[k].strip()}' for k in sorted(signed)), '', names, 'UNSIGNED-PAYLOAD'])
    text = '\n'.join(['AWS4-HMAC-SHA256', stamp, scope, hashlib.sha256(request.encode()).hexdigest()])
    digest = ('AWS4' + secret).encode()
    for part in (*scope.split('/'), text):
        digest = hmac.new(digest, part.encode(), hashlib.sha256).digest()
    return f'{url.scheme}://{url.netloc}{path}?{encoded}&X-Amz-Signature={digest.hex()}'


def call(method, key='', body=None, headers=None, query=None, limit=1024 * 1024, partial=False, into=None, timeout=TIMEOUT):
    """One request from the server. Returns (headers, body). `partial` allows stopping at `limit`; `into` receives the body in pieces."""
    req = urllib.request.Request(sign(method, key, headers=headers, query=query), data=body, method=method,
                                 headers={'Content-Type': 'application/octet-stream', **(headers or {})} if body is not None else headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if into:
                total = 0
                while piece := response.read(1024 * 1024):
                    total += len(piece)
                    if total > limit: raise StorageError('The stored file is larger than expected.')
                    into.write(piece)
                if total != int(response.headers.get('Content-Length') or total): raise StorageError('The download from recording storage was cut short. Try again.')
                return response.headers, None
            data = response.read(limit + 1)
            if partial: return response.headers, data[:limit]
            if len(data) > limit: raise StorageError('The stored file is larger than expected.')
            return response.headers, data
    except urllib.error.HTTPError as exc:
        exc.close()
        reason = {403: 'Recording storage refused the request. Check the access key and its permissions.',
                  404: 'The file or bucket was not found in recording storage.'}.get(exc.code, f'Recording storage returned an error ({exc.code}).')
        raise StorageError(reason, exc.code) from None
    except (OSError, ValueError) as exc:
        if isinstance(exc, StorageError): raise
        raise StorageError('Recording storage could not be reached. Check S3_ENDPOINT.') from None


def size(key):
    """Size in bytes, or None when the object does not exist."""
    try:
        return int(call('HEAD', key)[0].get('Content-Length') or 0)
    except StorageError as exc:
        if exc.code == 404: return None
        raise


def get(key, limit): return call('GET', key, limit=limit)[1]
def head(key, length): return call('GET', key, headers={'range': f'bytes=0-{length - 1}'}, limit=length, partial=True)[1]
def put(key, data): call('PUT', key, body=data)


def put_file(key, stream):
    """Send an open file without reading it all into memory."""
    length = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    call('PUT', key, body=stream, headers={'content-length': str(length)}, timeout=120)


def get_file(key, limit):
    """Return an open temporary file holding the object."""
    out = tempfile.TemporaryFile()
    try:
        call('GET', key, limit=limit, into=out, timeout=120)
    except BaseException:
        out.close()
        raise
    out.seek(0)
    return out


def files(prefix):
    """[(key, size)] for up to 1000 objects."""
    try:
        tree = ElementTree.fromstring(call('GET', query={'list-type': '2', 'prefix': prefix})[1])
        found = [{e.tag.rpartition('}')[2]: e.text for e in item} for item in tree if item.tag.endswith('Contents')]
        return [(f['Key'], int(f['Size'])) for f in found]
    except (ElementTree.ParseError, KeyError, TypeError):
        raise StorageError('Recording storage sent a list this app can\'t read.') from None


def delete(key):
    try:
        call('DELETE', key)
    except StorageError as exc:
        if exc.code != 404: raise


def upload_link(key, length):
    """The signed Content-Length makes storage refuse a file of any other size."""
    return sign('PUT', key, expires=3600, headers={'content-length': length})


def download_link(key, filename):
    disposition = "attachment; filename*=UTF-8''" + urllib.parse.quote(filename, safe='')
    return sign('GET', key, query={'response-content-disposition': disposition, 'response-content-type': 'application/octet-stream', 'response-cache-control': 'no-store'})


def cors_rules(origin):
    return [{'AllowedOrigins': [origin], 'AllowedMethods': ['PUT'], 'AllowedHeaders': ['*'], 'MaxAgeSeconds': 3600}]


def allow_origin(origin):
    """Let browsers on this site upload. Returns False if the bucket has other rules that must be edited by hand."""
    try:
        tree = ElementTree.fromstring(call('GET', query={'cors': ''})[1])
    except StorageError as exc:
        if exc.code != 404: raise
        tree = []
    rules = [{kind: [e.text for e in rule if e.tag.endswith(kind)] for kind in ('AllowedOrigin', 'AllowedMethod', 'AllowedHeader')}
             for rule in tree if rule.tag.endswith('CORSRule')]
    if any({origin, '*'} & set(r['AllowedOrigin']) and 'PUT' in r['AllowedMethod'] and r['AllowedHeader'] for r in rules):
        return True
    if rules: return False
    body = (f'<CORSConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><CORSRule><AllowedOrigin>{escape(origin)}</AllowedOrigin><AllowedMethod>PUT</AllowedMethod>'
            '<AllowedHeader>*</AllowedHeader><MaxAgeSeconds>3600</MaxAgeSeconds></CORSRule></CORSConfiguration>').encode()
    call('PUT', query={'cors': ''}, body=body, headers={'content-md5': base64.b64encode(hashlib.md5(body).digest()).decode(), 'content-type': 'application/xml'})
    return True


def check(origin):
    """Try everything the app needs. Returns [(what, ok, message)]."""
    key, data, results = f'checks/{os.urandom(8).hex()}', b'Training Studio storage check', []

    def attempt(what, action):
        try:
            ok = action() is not False
            results.append((what, ok, '' if ok else 'The result was not what was expected.'))
        except StorageError as exc:
            results.append((what, False, str(exc)))
        return results[-1][1]
    if attempt('Save a file', lambda: put(key, data)):
        attempt('Read it back', lambda: get(key, 1000) == data)
        attempt('Delete it', lambda: (delete(key), size(key))[1] is None)
        attempt('Allow uploads from this site', lambda: allow_origin(origin))
        if not results[-1][1]:
            results[-1] = (results[-1][0], False, 'The access key can\'t change this, or the bucket already has other CORS rules. Add the rule below in your storage provider\'s dashboard.')
    return results
