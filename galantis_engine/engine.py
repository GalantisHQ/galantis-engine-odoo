"""The API of Galantis Engine, and an email of Odoo in the shape that API takes. Nothing here needs a database."""
import base64
import hashlib
import json
import logging
import mimetypes
import re
import time
from email.utils import getaddresses

import requests

_logger = logging.getLogger(__name__)

BASE = 'https://api.engine.galantis.com/api/v1'
VERSION = '1.0.0'
CONSOLE = 'https://console.engine.galantis.com'

MOST_COPIES = 10
MOST_FILES = 20
MOST_BYTES = 10_000_000
MOST_WORDS = {'html': 262_144, 'text': 92_160}
LONG_HTML = 92_160  # above it the unsubscribe line stands at the top, and an email app can cut the end off
MOST_HEADERS = 10
MOST_HEADER = 500
TEST_HOST = '@test.galantisemail.com'
INFO = 'X-Galantis-Odoo'

# A refusal about one address. The other people of the same email still get theirs.
ABOUT_ONE = {
    'recipient_suppressed', 'recipient_not_accepted', 'recipient_invalid', 'recipient_held_twice',
    'consent_missing', 'consent_revoked', 'frequency_cap_reached',
}

# What the API answers, in the words of somebody who has never seen an API.
WORDS = {
    'no_answer': "Galantis Engine gave no answer. Press Retry in a few minutes: nobody gets the email twice.",
    'key_wrong': "This isn't a key that Galantis Engine knows. Copy the key again, with no spaces, and paste it under Settings, Galantis Engine.",
    'key_ended': "This key doesn't work any more. Make a new one in the console of Galantis Engine and paste it under Settings, Galantis Engine.",
    'insufficient_scope': "This key may not do this. Make a key with Full access in the console of Galantis Engine.",
    'recipient_suppressed': "This person gets no more email from you: the address bounced before, or the person unsubscribed or reported your email as spam.",
    'recipient_not_accepted': "No email can go to this address.",
    'recipient_invalid': "This isn't an email address. Correct it in the contact.",
    'magic_recipient_required': "A sandbox key reaches nobody. Paste a production key under Settings, Galantis Engine.",
    'sending_domain_unverified': "Your domain isn't verified in Galantis Engine now. Open Domains in the console, check the DNS records, then send the email again.",
    'sender_not_confirmed': "This key may not send from this address. Ask an owner or admin of your Galantis project to make the key.",
    'engine_plan_limit_reached': "The emails of your plan are used up. Choose a larger plan under Billing in the console, then press Retry.",
    'engine_overage_cap_reached': "Your project reached the limit you set for extra emails. Change it under Billing in the console, then press Retry.",
    'engine_payment_held': "An invoice of your Galantis account is still open. Pay it under Billing in the console, then press Retry.",
    'attachment_type_refused': "One of the files can't be sent by email, such as a program or an Office file with macros. Send a link to it.",
    'attachment_too_large': "The files are larger than 10 MB together. Send a link to them.",
    'attachment_name_invalid': "One of the files has a name that can't be sent. Rename it, then send the email again.",
    'too_many_people': "This email goes to more than 11 addresses at once. Send it in parts.",
    'too_many_files': "This email has more than 20 files. Put them in one zip file.",
    'words_too_long': "The text of this email is too long: 90 KB of text or 256 KB of HTML is the most. Put a part of it in a file.",
    'no_words': "This email has no text.",
    'mailing': "Mailings don't go through this mail server. Choose another one under Email Marketing, Configuration, Settings, Dedicated Server.",
}


class Refusal(Exception):
    """Why an email didn't leave. ``str()`` of it is what a person reads."""

    def __init__(self, code, text='', unknown=False, pointer='', subject=''):
        self.code = code
        self.unknown = unknown  # nobody knows whether the email left: try again under the same key
        self.pointer = pointer
        self.subject = subject
        super().__init__(WORDS.get(code) or _plain(text) or f"Galantis Engine didn't take this email ({code}).")

    @property
    def about_one(self):
        return self.code in ABOUT_ONE


def _plain(text):
    """The sentences of the API without those that only a programmer can use."""
    sentences = re.split(r'(?<=[.!?])\s+', (text or '').strip())
    return ' '.join(s for s in sentences if 'Idempotency' not in s and '`' not in s)


class Api:
    """One key and one connection."""

    def __init__(self, key):
        self.http = requests.Session()
        self.http.headers.update({
            'Authorization': f'Bearer {key}',
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            'User-Agent': f'galantis-engine-odoo/{VERSION}',
            'Galantis-Client': f'odoo/{VERSION}',
        })

    def close(self):
        self.http.close()

    def call(self, method, path, body=None, key=None, params=None, tries=3):
        """The answer, or a Refusal. A call without an answer is made again under the same key, so its work is done once."""
        data = body if isinstance(body, bytes) else None if body is None else dumps(body)
        wait = 1
        for turn in range(1, tries + 1):
            try:
                answer = self.http.request(
                    method, BASE + path, data=data, params=params, allow_redirects=False,
                    headers={'Idempotency-Key': key} if key else None,
                    timeout=(10, 20 + len(data or b'') // 250_000))
            except requests.RequestException as error:
                _logger.info("Galantis Engine: no answer, turn %s: %s", turn, error.__class__.__name__)
                refusal = Refusal('no_answer', unknown=True)
            else:
                if answer.status_code == 204:
                    return {}
                refusal = self._refusal(answer)
                if not refusal:
                    return answer.json()
                if not refusal.unknown:
                    raise refusal
                wait = int(answer.headers.get('Retry-After') or 0) or wait
            if turn == tries or wait > 10:
                raise refusal
            time.sleep(wait)
            wait *= 2

    @staticmethod
    def _refusal(answer):
        try:
            body = answer.json()
        except ValueError:
            body = None
        status = answer.status_code
        if status < 300 and isinstance(body, dict):
            return None
        error = body.get('error') if isinstance(body, dict) and isinstance(body.get('error'), dict) else {}
        detail = (error.get('details') or [{}])[0]
        code = detail.get('rule') or error.get('code') or f'http_{status}'
        if status == 401:
            return Refusal('key_ended' if code in ('credential_revoked', 'credential_expired') else 'key_wrong')
        if status == 429 or status >= 500 or status < 400 or code == 'idempotency_in_flight':
            return Refusal('no_answer', unknown=True)
        return Refusal(
            code, ' '.join(filter(None, [detail.get('message') or error.get('message'), error.get('fix')])),
            pointer=detail.get('pointer') or '', subject=detail.get('subject') or '')


def dumps(body):
    """Always the same bytes for the same email: the API holds them against its Idempotency-Key."""
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


# ----------------------------------------------------------------------
# An email of Odoo in the shape of the API
# ----------------------------------------------------------------------

def one_line(text):
    return re.sub(r'[\x00-\x20\x7f\u2028\u2029]+', ' ', str(text or '')).strip()


def addresses(value):
    """Each address of a header, as (name, address)."""
    return [(one_line(name), address.strip()) for name, address in getaddresses([str(value or '')]) if '@' in address]


def with_name(name, address):
    if not name:
        return address
    if re.search(r'[()<>\[\]:;@\\,."]', name):
        name = '"%s"' % re.sub(r'(["\\])', r'\\\1', name)
    return f'{name} <{address}>'


def build(message, people, category, domains=(), sandbox=False, tags=()):
    """The body of ``POST /messages``.

    :param message: the email.message.EmailMessage that Odoo made
    :param people: the addresses that get this email. The header To can name more: Odoo writes the other
        followers in it, who get an email of their own
    :param domains: the domains we may send from
    :raises Refusal: where the API would refuse it for sure
    """
    if len(people) > MOST_COPIES + 1:
        raise Refusal('too_many_people')
    seen = {address.lower() for header in ('To', 'Cc') for _name, address in addresses(message[header])}
    first, others = people[0], people[1:]
    body = {
        'to': goes_to(first, sandbox),
        'category': category,
        'subject': _subject(message['Subject']),
        'headers': _headers(message),
    }
    cc = [goes_to(one, sandbox) for one in others if one.lower() in seen]
    bcc = [goes_to(one, sandbox) for one in others if one.lower() not in seen]
    if cc:
        body['cc'] = cc
    if bcc:
        body['bcc'] = bcc
    body.update(_sender(message, domains))
    html, text = _words(message)
    files = _files(message)
    if html:
        html = _pictures(html, files)
        if len(html.encode()) > LONG_HTML:
            html = re.sub(r'<!--(?!\[if).*?-->', '', html, flags=re.S)
            html = re.sub(r'>\s+<', '> <', html)
        body['html'] = html
    if text and not (html and len(text.encode()) > MOST_WORDS['text']):
        body['text'] = text  # left out, the API makes it from the html
    if not (html or '').strip() and not (text or '').strip():
        raise Refusal('no_words')
    if any(len(body.get(place, '').encode()) > most for place, most in MOST_WORDS.items()):
        raise Refusal('words_too_long')
    if len(files) > MOST_FILES:
        raise Refusal('too_many_files')
    if sum(len(content) for _name, content, _cid in files) > MOST_BYTES:
        raise Refusal('attachment_too_large')
    if files:
        body['attachments'] = [
            {'filename': name, 'content': base64.b64encode(content).decode(), **({'content_id': cid} if cid else {})}
            for name, content, cid in files]
    if tags:
        body['tags'] = [{'name': name, 'value': value} for name, value in tags]
    return body


def goes_to(address, sandbox):
    """With a sandbox key nobody gets an email. A test address keeps the outcome that it names. Any other becomes one
    that delivers, with a label of its own, so that a report finds its person."""
    if not sandbox or address.lower().endswith(TEST_HOST):
        return address
    return f'delivered+{hashlib.sha256(address.lower().encode()).hexdigest()[:12]}{TEST_HOST}'


def _subject(subject):
    subject = one_line(subject) or '(no subject)'
    return subject if len(subject) <= 255 else subject[:254] + '\u2026'


def _sender(message, domains):
    """The sender, on a verified domain, and where an answer goes."""
    name, address = (addresses(message['From']) or [('', '')])[0]
    answer = addresses(message['Reply-To'])[:1]
    if domains and address.rpartition('@')[2].lower() not in domains:
        if address and not answer:
            answer = [(name, address)]
        address = f'notifications@{domains[0]}'
    sender = {'from': with_name(name, address)}
    if answer:
        sender['reply_to'] = with_name(*answer[0])
    return sender


def _headers(message):
    """References leads an answer back to its record in Odoo: the API writes a Message-ID of its own."""
    own_id = one_line(message['Message-Id'])
    references = one_line(message['References']).split()
    if own_id and own_id not in references:
        references.append(own_id)
    while len(references) > 1 and len(' '.join(references)) > MOST_HEADER:
        references.pop(0)
    headers = {'References': ' '.join(references)} if references else {}
    for name, value in message.items():
        value = one_line(value)
        lower = name.lower()
        if (lower not in ('in-reply-to', 'auto-submitted', 'importance') and not lower.startswith('x-')) \
                or lower.startswith(('x-galantis-', 'x-confirm-reading-to')) \
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,76}', name) \
                or not 0 < len(value) <= MOST_HEADER or lower in {one.lower() for one in headers}:
            continue
        if len(headers) < MOST_HEADERS:
            headers[name] = value
    return headers


def _words(message):
    html, text = message.get_body(('html',)), message.get_body(('plain',))
    return html and html.get_content(), text and text.get_content()


STARTS = [
    (b'%PDF-', ('.pdf',)), (b'\x89PNG\r\n\x1a\n', ('.png', '.apng')), (b'GIF8', ('.gif',)),
    (b'\xff\xd8\xff', ('.jpg', '.jpeg', '.jpe', '.jfif')),
]


def _files(message):
    """[(name, bytes, content id)]. The ending of a name follows the file itself: a PNG that is named .jpg is refused."""
    files = []
    for part in message.iter_attachments():
        content = part.get_payload(decode=True)
        if not content:
            continue
        name = re.sub(r'[\x00-\x1f\x7f/\\:\u200b-\u200f\u202a-\u202e]+', '-', part.get_filename() or '').replace('=?', '-').strip(' .')
        stem, dot, ending = name.rpartition('.')
        for start, endings in STARTS:
            if content.startswith(start) and f'.{ending.lower()}' not in endings:
                known = dot and mimetypes.guess_type(name)[0]
                name = (stem if known else name or 'file') + endings[0]
        if '.' not in name:
            name = (name or 'file') + (mimetypes.guess_extension(part.get_content_type()) or '.txt')
        while len(name.encode()) > 255:
            stem, _dot, ending = name.rpartition('.')
            name = f'{stem[:-1]}.{ending}'
        files.append((name, content, one_line(part['Content-ID']).strip('<>')))
    return files


def _pictures(html, files):
    """A picture that is written in the html itself goes along as a file: many mail programs show only that."""
    def as_file(found):
        try:
            content = base64.b64decode(re.sub(r'\s+', '', found[3]), validate=True)
        except ValueError:
            return found[0]
        cid = f'picture-{len(files) + 1}'
        files.append((f'{cid}.{ {"jpeg": "jpg"}.get(found[2], found[2]) }'.replace(' ', ''), content, cid))
        return f'{found[1]}cid:{cid}'
    return re.sub(r'(\bsrc=["\'])data:image/(png|jpeg|jpg|gif|webp);base64,([A-Za-z0-9+/=\s]+)', as_file, html)
