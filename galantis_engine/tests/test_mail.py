import base64
import contextlib
import hashlib
import hmac
import json
import time
import uuid
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.base.models.ir_mail_server import MailDeliveryException

from .. import engine
from .test_engine import PNG

FULL = ['messages:send', 'messages:read', 'webhooks:manage', 'webhooks:read', 'sender_identities:read']


class Answer:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def json(self):
        return self.body


def error(status, rule, message='', **detail):
    return Answer(status, {'error': {'code': 'validation_failed', 'message': message, 'fix': '', 'details': [{'rule': rule, 'message': message, **detail}]}})


class FakeApi:
    """Answers as the API does: the same key gives the first answer again, and a key belongs to one body."""

    def __init__(self):
        self.calls, self.next, self.kept, self.mails = [], [], {}, {}
        self.scopes, self.environment, self.domains = FULL, 'production', [('yourcompany.com', 'verified')]
        self.webhook = None
        self.copies = {}  # {the id of the message to somebody in cc or bcc: the address}

    @property
    def sent(self):
        return [json.loads(call['data']) for call in self.calls if call['path'] == '/messages' and call['method'] == 'POST']

    def request(self, method, url, data=None, params=None, headers=None, **_kwargs):
        path = url.removeprefix(engine.BASE)
        self.calls.append({'method': method, 'path': path, 'data': data, 'key': (headers or {}).get('Idempotency-Key'), 'params': params})
        if path == '/auth/credential':
            return Answer(200, {'scopes': self.scopes, 'environment': self.environment})
        if path == '/sending-domains' and self.environment == 'sandbox':
            return error(409, 'sandbox_operation_unavailable')
        if path == '/sending-domains':
            return Answer(200, {'data': [{'domain': one, 'domain_ascii': one, 'status': status} for one, status in self.domains]})
        if path == '/webhook-endpoints':
            self.webhook = {'id': str(uuid.uuid4()), 'state': 'active', **json.loads(data)}
            return Answer(201, {'secret': 's' * 64, 'endpoint': self.webhook})
        if path.startswith('/webhook-endpoints/'):
            return Answer(204) if method == 'DELETE' else Answer(200, self.webhook)
        if method == 'GET' and path == '/messages':
            tag = params['tag'].partition(':')[2]
            return Answer(200, {'data': [{'id': one, 'recipient_role': None} for one, body in self.mails.items()
                                         if {'name': 'odoo_mail', 'value': tag} in body['tags']]})
        if method == 'GET':
            one, _slash, page = path.removeprefix('/messages/').partition('/')
            if page == 'timeline':
                return Answer(200, {'message': {'id': one, 'to': self.copies[one]}, 'timeline': []})
            return Answer(200, {'message': {'id': one}})  # a message by itself doesn't say its address
        key = headers['Idempotency-Key']
        if key in self.kept:
            first, answer = self.kept[key]
            return answer if first == data else error(409, 'idempotency_key_reused')
        answer = self.next.pop(0) if self.next else None
        lost = answer == 'lost'
        if isinstance(answer, Exception):
            raise answer
        if not answer or lost:
            answer = Answer(202, {'id': str(uuid.uuid4()), 'status': 'queued'})
            self.mails[answer.body['id']] = json.loads(data)
        if answer.status_code < 429:
            self.kept[key] = (data, answer)
        if lost:
            raise engine.requests.ConnectionError
        return answer


def refused(reason, place=None):
    return Answer(202, {'id': str(uuid.uuid4()), 'status': 'refused', 'decision': {'reason': reason, 'fix': 'Stop.'}, **({'refused_recipient': place} if place else {})})


class Common(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.config_parameter'].sudo().search([('key', '=', 'web.base.url')]).value = 'https://odoo.yourcompany.com'
        cls.env['ir.mail_server'].search([]).active = False
        cls.env.company.alias_domain_id = cls.env['mail.alias.domain'].search([('name', '=', 'yourcompany.com')], limit=1) \
            or cls.env['mail.alias.domain'].create({'name': 'yourcompany.com'})
        cls.ada, cls.bob, cls.cleo = cls.env['res.partner'].create([
            {'name': name, 'email': f'{name.lower()}@example.com'} for name in ('Ada', 'Bob', 'Cleo')])
        cls.env.user.partner_id.email = 'tom@yourcompany.com'
        cls.order = cls.env['res.partner'].create({'name': 'A record with a chatter'})
        cls.log = cls.env['galantis.engine.email']
        cls.log.search([]).unlink()

    @contextlib.contextmanager
    def engine(self, api=None):
        api = api or FakeApi()
        real = engine.requests.Session.request

        def request(session, method, url, **kwargs):
            return api.request(method, url, **kwargs) if url.startswith(engine.BASE) else real(session, method, url, **kwargs)

        with patch.object(engine.requests.Session, 'request', request), \
                patch.object(engine.time, 'sleep'), \
                patch.object(type(self.env['ir.mail_server']), '_disable_send', return_value=False):
            yield api

    def connect(self, key='gk_live'):
        self.env['ir.mail_server']._galantis_engine_connect(key)
        return self.env['ir.mail_server']._galantis_engine_server()

    def post(self, partners, **kwargs):
        message = self.order.message_post(
            body='Hello', subject='A quotation', message_type='comment', subtype_xmlid='mail.mt_comment',
            partner_ids=partners.ids, force_send=True, **kwargs)
        self.env.flush_all()
        return message

    def states(self, message):
        return {one.res_partner_id.name: one.notification_status for one in message.notification_ids if one.notification_type == 'email'}


@tagged('post_install', '-at_install')
class TestConnect(Common):
    def test_makes_the_server(self):
        with self.engine() as api:
            server = self.connect(' gk_live\n')
        self.assertEqual((server.smtp_authentication, server.from_filter, server.smtp_pass), ('galantis', 'yourcompany.com', 'gk_live'))
        self.assertTrue(api.webhook['url'].startswith('https://odoo.yourcompany.com/galantis_engine/webhook/'))
        self.assertFalse(server.galantis_engine_reports)

    def test_plain_words(self):
        with self.engine() as api:
            api.domains = [('yourcompany.com', 'setting_up')]
            with self.assertRaisesRegex(UserError, "yourcompany.com isn't verified yet"):
                self.connect()
            api.domains = []
            with self.assertRaisesRegex(UserError, 'add your domain'):
                self.connect()
            api.scopes = ['messages:send']
            with self.assertRaisesRegex(UserError, 'Type your domain'):
                self.connect()
            self.assertFalse(self.env['ir.mail_server']._galantis_engine_server())
            self.env['ir.mail_server']._galantis_engine_connect('gk_live', 'yourcompany.com')
            self.assertIn('Full access', self.env['ir.mail_server']._galantis_engine_server().galantis_engine_reports)

    def test_no_public_address(self):
        parameter = self.env['ir.config_parameter'].sudo().search([('key', '=', 'web.base.url')])
        for url in ('http://localhost:8069', 'https://192.168.1.5', 'http://odoo.yourcompany.com', 'https://odoo.local'):
            parameter.value = url
            with self.engine() as api:
                self.assertIn('no public https address', self.connect().galantis_engine_reports)
                self.assertFalse(api.webhook)


@tagged('post_install', '-at_install')
class TestSend(Common):
    def test_everything_survives(self):
        files = [('Quotation S00006.pdf', b'%PDF-1.7 x'), ('logo.jpg', PNG), ('invitation.ics', b'BEGIN:VCALENDAR'), ('empty.txt', b'')]
        with self.engine() as api:
            self.connect()
            message = self.post(self.ada, attachments=files)
        body = api.sent[0]
        self.assertEqual((body['to'], body['category']), ('ada@example.com', 'transactional'))
        self.assertIn('<tom@yourcompany.com>', body['from'])
        self.assertIn('catchall@yourcompany.com', body['reply_to'])
        self.assertIn(message.message_id, body['headers']['References'])
        self.assertIn('Hello', body['html'])
        self.assertIn('Hello', body['text'])
        self.assertEqual([one['filename'] for one in body['attachments']], ['Quotation S00006.pdf', 'logo.png', 'invitation.ics'])
        self.assertEqual(base64.b64decode(body['attachments'][0]['content']), b'%PDF-1.7 x')
        self.assertEqual(self.states(message), {'Ada': 'pending'})

    def test_two_people_and_one_refusal(self):
        """The one who gets nothing doesn't keep the email from the others, and Retry reaches only them who got nothing."""
        with self.engine() as api:
            self.connect()
            api.next = [None, refused('recipient_suppressed'), None]
            message = self.post(self.ada + self.bob + self.cleo)
            self.assertEqual([one['to'] for one in api.sent], ['ada@example.com', 'bob@example.com', 'cleo@example.com'])
            self.assertFalse(any('cc' in one for one in api.sent))
            self.assertEqual(self.states(message), {'Ada': 'pending', 'Bob': 'exception', 'Cleo': 'pending'})
            mail = self.env['mail.mail'].search([('mail_message_id', '=', message.id)])
            self.assertEqual(mail.state, 'exception')
            self.assertIn('bob@example.com: This person gets no more email', mail.failure_reason)
            keys = [call['key'] for call in api.calls if call['path'] == '/messages']
            mail.action_retry()
            mail.send()
            self.assertEqual([one['to'] for one in api.sent][3:], ['bob@example.com'])
            self.assertNotIn(api.calls[-1]['key'], keys, "an old key would only give the old refusal")
        self.assertEqual(self.states(message), {'Ada': 'pending', 'Bob': 'pending', 'Cleo': 'pending'})

    def test_a_lost_answer(self):
        """The first try left and its answer got lost: the same key and the same bytes, so one email."""
        with self.engine() as api:
            self.connect()
            api.next = ['lost']
            message = self.post(self.ada)
        tries = [(call['key'], call['data']) for call in api.calls if call['path'] == '/messages']
        self.assertEqual((len(tries), len(set(tries)), len(api.mails)), (2, 1, 1))
        self.assertEqual(self.states(message), {'Ada': 'pending'})

    def test_no_answer_then_retry(self):
        with self.engine() as api:
            self.connect()
            api.next = [engine.requests.ConnectionError(), Answer(503), 'lost']
            message = self.post(self.ada)
            self.assertEqual(self.states(message), {'Ada': 'exception'})
            mail = self.env['mail.mail'].search([('mail_message_id', '=', message.id)])
            self.assertIn('nobody gets the email twice', mail.failure_reason)
            mail.action_retry()
            mail.send()
            self.assertEqual(len(api.mails), 1)
            self.assertEqual(len({call['key'] for call in api.calls if call['path'] == '/messages'}), 1)
            self.assertEqual(self.states(message), {'Ada': 'pending'})

    def test_a_day_later(self):
        """After a day the API forgot the key. The tag of the email says that it left."""
        with self.engine() as api:
            self.connect()
            api.next = [engine.requests.ConnectionError(), engine.requests.ConnectionError(), 'lost']
            message = self.post(self.ada)
            row = self.log.search([('mail_message_id', '=', message.id)])
            row.key_since = '2026-01-01 00:00:00'
            api.kept.clear()
            mail = self.env['mail.mail'].search([('mail_message_id', '=', message.id)])
            mail.action_retry()
            mail.send()
            self.assertEqual((len(api.mails), row.state), (1, 'sent'))
            self.assertIn(row.galantis_id, api.mails)

    def test_copies(self):
        with self.engine() as api:
            self.connect()
            api.next = [refused('recipient_suppressed', '/cc/0')]
            mail = self.env['mail.mail'].create({
                'subject': 'x', 'body_html': '<p>x</p>', 'email_from': 'tom@yourcompany.com',
                'email_to': 'ada@example.com, bob@example.com', 'email_cc': 'cleo@example.com'})
            mail.send()
        self.assertEqual(api.sent[0]['cc'], ['bob@example.com', 'cleo@example.com'])
        self.assertEqual((api.sent[1]['to'], api.sent[1]['cc']), ('ada@example.com', ['cleo@example.com']))
        self.assertEqual(mail.state, 'exception')
        self.assertIn('bob@example.com', mail.failure_reason)

    def test_another_sender(self):
        """Somebody whose address is on another domain writes from ours, and gets the answers."""
        with self.engine() as api:
            self.connect()
            self.env['mail.mail'].create({
                'subject': 'x', 'body_html': '<p>x</p>', 'email_from': '"Sam" <sam@gmail.com>', 'email_to': 'ada@example.com',
                'reply_to': False, 'mail_server_id': self.env['ir.mail_server']._galantis_engine_server().id}).send()
        self.assertEqual((api.sent[0]['from'], api.sent[0]['reply_to']), ('Sam <notifications@yourcompany.com>', 'Sam <sam@gmail.com>'))

    def test_the_domain_is_no_longer_verified(self):
        with self.engine() as api:
            self.connect()
            api.next = [error(422, 'sending_domain_unverified', pointer='/from')]
            message = self.post(self.ada + self.bob)
        self.assertEqual(len(api.sent), 1, "it goes wrong for everybody, so the second is not tried")
        self.assertEqual(self.states(message), {'Ada': 'exception', 'Bob': 'exception'})
        self.assertIn("isn't verified", message.notification_ids[:1].failure_reason)

    def test_login_link(self):
        user = self.env['res.users'].with_context(no_reset_password=True).create({'name': 'Lena', 'login': 'lena@example.com', 'email': 'lena@example.com'})
        with self.engine() as api:
            self.connect()
            user.action_reset_password()
            self.env['mail.mail'].search([('state', '=', 'outgoing')]).send()
        self.assertEqual([one['category'] for one in api.sent], ['authentication'])
        self.assertFalse(self.log.search([('email', '=', 'lena@example.com')]).subject)

    def test_a_mailing_stays_away(self):
        with self.engine() as api:
            server = self.connect()
            other = self.env['ir.mail_server'].create({'name': 'Other', 'smtp_host': 'localhost', 'from_filter': 'yourcompany.com', 'sequence': 99})
            values = {'subject': 'x', 'body_html': '<p>x</p>', 'email_from': 'tom@yourcompany.com', 'email_to': 'ada@example.com',
                      'headers': "{'List-Unsubscribe': '<https://x.example>'}"}
            mailing, letter = self.env['mail.mail'].create([values, {**values, 'headers': False}])
            groups = {ids[0]: chosen for chosen, _alias, _from, ids in (mailing + letter)._split_by_mail_configuration()}
            self.assertEqual(groups, {mailing.id: other.id, letter.id: server.id})
            mailing.mail_server_id = server
            with self.assertRaisesRegex(MailDeliveryException, 'Dedicated Server'):
                mailing.send(raise_exception=True)
            self.assertFalse(api.sent)

    def test_sandbox(self):
        """With a sandbox key nobody gets an email, whatever other server there is."""
        self.env['ir.mail_server'].create({'name': 'Other', 'smtp_host': 'localhost', 'from_filter': 'tom@yourcompany.com', 'sequence': 1})
        self.bob.email = 'bounced@test.galantisemail.com'
        with self.engine() as api:
            api.environment = 'sandbox'
            self.assertTrue(self.connect().galantis_engine_sandbox)
            message = self.post(self.ada + self.bob)
            ada = engine.goes_to('ada@example.com', True)
            self.assertRegex(ada, r'^delivered\+[0-9a-f]{12}@test\.galantisemail\.com$')
            self.assertCountEqual([one['to'] for one in api.sent], [ada, 'bounced@test.galantisemail.com'])
            self.assertEqual(set(self.log.search([('mail_message_id', '=', message.id)]).mapped('sandbox')), {True})

    def test_limits(self):
        with self.engine() as api:
            self.connect()
            mail = self.env['mail.mail'].create({
                'subject': 'y' * 300, 'body_html': '<p>%s</p>' % ('<b>w</b>\n        ' * 6000), 'email_from': 'tom@yourcompany.com',
                'references': ' '.join(f'<{n:060}@example.com>' for n in range(12)), 'email_to': 'ada@example.com'})
            mail.send()
            body = api.sent[0]
            self.assertEqual(len(body['subject']), 255)
            self.assertLess(len(body['html'].encode()), 92_160)  # the blanks of a layout are left out of a long one
            self.assertLessEqual(len(body['headers']['References']), 500)
            self.assertIn(mail.message_id, body['headers']['References'])
            newsletter, long = self.env['mail.mail'].create([
                {'subject': 'y', 'body_html': '<p>%s</p>' % ('word ' * many), 'email_from': 'tom@yourcompany.com', 'email_to': 'ada@example.com'}
                for many in (40000, 60000)])
            (newsletter + long).send()
        self.assertEqual(newsletter.state, 'sent')
        self.assertNotIn('text', api.sent[1])  # above 90 KB, and the API makes it from the html
        self.assertIn('256 KB of HTML is the most', long.failure_reason)
        self.assertEqual(len(api.sent), 2)

    def test_picture_in_the_html(self):
        with self.engine() as api:
            self.connect()
            picture = base64.b64encode(PNG).decode()
            message = self.env['ir.mail_server']._build_email__(
                'tom@yourcompany.com', ['ada@example.com'], 'x', f'<img src="data:image/png;base64,{picture}">', subtype='html')
            self.env['ir.mail_server'].send_email(message)
        self.assertEqual(api.sent[0]['html'].strip(), '<img src="cid:picture-1">')
        self.assertEqual(api.sent[0]['attachments'], [{'filename': 'picture-1.png', 'content': picture, 'content_id': 'picture-1'}])


@tagged('post_install', '-at_install')
class TestReports(Common, HttpCase):
    def report(self, server, event, row, secret=None, **data):
        raw = json.dumps({'id': 'd1', 'event': event, 'version': 1, 'occurred_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                          'data': {'message_id': row and row.galantis_id or str(uuid.uuid4()), 'channel': 'email', **data}}).encode()
        now = int(time.time())
        right = hmac.new((secret or server.galantis_engine_secret).encode(), f'{now}.d1.'.encode() + raw, hashlib.sha256).hexdigest()
        self.env.flush_all()
        answer = self.url_open(f'/galantis_engine/webhook/{server.galantis_engine_token}', data=raw, headers={
            'Content-Type': 'application/json', 'Galantis-Delivery-Id': 'd1', 'Galantis-Signature': f't={now},v1={right}'})
        self.env.invalidate_all()
        return answer.status_code

    def test_reports(self):
        with self.engine():
            server = self.connect()
            message = self.post(self.ada + self.bob + self.cleo)
        ada, bob, cleo = self.log.search([('mail_message_id', '=', message.id)], order='id')
        self.assertEqual(self.report(server, 'message.delivered', ada, secret='wrong'), 401)
        self.assertEqual(self.states(message)['Ada'], 'pending')
        self.assertEqual(self.report(server, 'message.delivered', ada), 200)
        self.assertEqual(self.report(server, 'message.bounced', bob, bounce='permanent'), 200)
        self.assertEqual(self.report(server, 'message.delivered', bob), 200, "late, and it changes nothing")
        self.assertEqual(self.report(server, 'message.delivered', cleo), 200)
        self.assertEqual(self.report(server, 'message.complained', cleo), 200)
        self.assertEqual(self.states(message), {'Ada': 'sent', 'Bob': 'bounce', 'Cleo': 'exception'})
        self.assertEqual(set(self.env['mail.blacklist'].search([]).mapped('email')) & {'ada@example.com', 'bob@example.com', 'cleo@example.com'},
                         {'bob@example.com', 'cleo@example.com'})

    def test_reports_on_copies(self):
        """Each person in cc has a message with an id of its own, which the report names."""
        with self.engine() as api:
            server = self.connect()
            self.env['mail.mail'].create({
                'subject': 'x', 'body_html': '<p>x</p>', 'email_from': 'tom@yourcompany.com',
                'email_to': 'ada@example.com, bob@example.com', 'email_cc': 'cleo@example.com'}).send()
            ada, bob, cleo = (self.log.search([('email', '=', f'{name}@example.com')]) for name in ('ada', 'bob', 'cleo'))
            copy = str(uuid.uuid4())
            api.copies[copy] = 'Bob@example.com'
            self.assertEqual(self.report(server, 'message.bounced', None, message_id=copy, bounce='permanent',
                                         sent_with=ada.galantis_id, recipient_role='cc'), 200)
        self.assertEqual((ada.state, bob.state, cleo.state, bob.galantis_id), ('sent', 'bounced', 'sent', copy))

    def test_copies_in_the_sandbox(self):
        """The same calls as with a production key, so a test shows what production does."""
        with self.engine() as api:
            api.environment = 'sandbox'
            server = self.connect()
            api.next = [refused('recipient_suppressed', '/cc/0')]
            self.env['mail.mail'].create({
                'subject': 'x', 'body_html': '<p>x</p>', 'email_from': 'tom@yourcompany.com',
                'email_to': 'ada@example.com, suppressed@test.galantisemail.com', 'email_cc': 'cleo@example.com'}).send()
            ada, cleo = (engine.goes_to(f'{name}@example.com', True) for name in ('ada', 'cleo'))
            self.assertEqual([(one['to'], one['cc']) for one in api.sent], [(ada, ['suppressed@test.galantisemail.com', cleo]), (ada, [cleo])])
            copy = str(uuid.uuid4())
            api.copies[copy] = cleo
            sent_with = self.log.search([('email', '=', 'ada@example.com')]).galantis_id
            self.assertEqual(self.report(server, 'message.bounced', None, message_id=copy, bounce='permanent', sent_with=sent_with, recipient_role='cc'), 200)
        self.assertEqual({one.email.partition('@')[0]: one.state for one in self.log.search([])}, {'ada': 'sent', 'suppressed': 'refused', 'cleo': 'bounced'})

    def test_faster_than_our_own_transaction(self):
        with self.engine():
            server = self.connect()
        ours = [{'name': 'odoo', 'value': self.log._site()}, {'name': 'odoo_mail', 'value': '0' * 32}]
        self.assertEqual(self.report(server, 'message.delivered', None, tags=ours), 503)
        self.assertEqual(self.report(server, 'message.delivered', None), 200, "an email of another program")

    def test_a_line_that_odoo_takes_back(self):
        """Odoo rolls back after it mailed a password link. The email left all the same."""
        with self.engine() as api:
            server = self.connect()
            with contextlib.closing(self.env.cr.savepoint()):
                self.env['mail.mail'].create({'subject': 'x', 'body_html': '<p>x</p>', 'email_from': 'tom@yourcompany.com', 'email_to': 'ada@example.com'}).send()
        self.assertFalse(self.log.search([]))
        self.env.cr.postcommit.run()
        self.env.invalidate_all()
        row = self.log.search([])
        self.assertEqual((row.email, row.state, [row.galantis_id]), ('ada@example.com', 'sent', list(api.mails)))
        self.assertEqual(self.report(server, 'message.delivered', row), 200)
        self.assertEqual(row.state, 'delivered')

    def test_temporary_bounce(self):
        with self.engine():
            server = self.connect()
            message = self.post(self.ada)
        self.report(server, 'message.bounced', self.log.search([('mail_message_id', '=', message.id)]), bounce='transient')
        self.assertEqual(self.states(message), {'Ada': 'bounce'})
        self.assertFalse(self.env['mail.blacklist'].search([('email', '=', 'ada@example.com')]))
