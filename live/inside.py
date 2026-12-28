# What a person does with the app, inside Odoo: run.py gives this to `odoo shell`, which knows `env`.
import base64
import json
import os
import sys
import time
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError

from odoo.addons.galantis_engine import engine

KEY = os.environ['GALANTIS_TEST_KEY']
engine.BASE = os.environ['GALANTIS_TEST_API'] + '/api/v1'
HOST = '@test.galantisemail.com'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
stamp = int(time.time())
calls = []
red = []
request = engine.requests.Session.request


bare = False


def without_headers(kwargs):
    """The same email without its headers, under a key of its own: the same for the same email."""
    body = {name: value for name, value in json.loads(kwargs['data']).items() if name != 'headers'}
    return {**kwargs, 'data': json.dumps(body), 'headers': {'Idempotency-Key': kwargs['headers']['Idempotency-Key'] + '-bare'}}


def heard(session, method, url, **kwargs):
    """Each call of the app, as it goes. A call to any other address stops the run."""
    global bare
    if not url.startswith(engine.BASE + '/'):
        sys.exit('RED    a call to another address')
    sends = method == 'POST' and url == engine.BASE + '/messages'
    answer = request(session, method, url, **(without_headers(kwargs) if sends and bare else kwargs))
    # Every email of Odoo carries headers. A test environment whose mail service does not say which ones it keeps
    # refuses each, so there an email goes without them, and the end of the run says so.
    if sends and not bare and answer.status_code == 422 and 'header_not_allowed' in answer.text:
        bare = True
        answer = request(session, method, url, **without_headers(kwargs))
    calls.append((method, url.removeprefix(engine.BASE), answer.status_code, answer.headers.get('Idempotent-Replayed') == 'true'))
    return answer


engine.requests.Session.request = heard


def hold(what, work):
    try:
        yes, seen = work()
    except Exception as error:  # noqa: BLE001
        yes, seen = False, f'{error.__class__.__name__}: {error}'
    if not yes:
        red.append(what)
    env.cr.commit()
    env.invalidate_all()
    print(f"{'green' if yes else 'RED  '}  {what}: {str(seen).replace(KEY, '(key)')}"[:300].replace('\n', ' '))
    return yes


log = env['galantis.engine.email']
servers = env['ir.mail_server']
env['ir.config_parameter'].sudo().search([('key', '=', 'web.base.url')]).value = f'https://odoo-live-{stamp}.example.com'
env.user.email = 'delivered' + HOST
env.cr.commit()


def wrong_key():
    try:
        servers._galantis_engine_connect('gk_nobody.knows-this')
    except UserError as error:
        return "isn't a key that Galantis Engine knows" in str(error) and not servers._galantis_engine_server(), error
    return False, 'it got in'


def connect():
    env['res.config.settings'].create({'galantis_engine_key': KEY}).action_galantis_engine_connect()
    server = servers._galantis_engine_server()
    seen = {'test mode': server.galantis_engine_sandbox, 'sends from': server.from_filter, 'webhook': server.galantis_engine_webhook, 'reports': server.galantis_engine_reports}
    return bool(server.galantis_engine_sandbox and server.galantis_engine_webhook and server.galantis_engine_secret and not server.galantis_engine_reports), seen


def button():
    env['res.config.settings'].create({}).action_galantis_engine_test()
    row = log.search([], limit=1)
    return row.state == 'sent' and row.email == 'delivered' + HOST and bool(row.galantis_id), (row.state, row.galantis_id)


hold('a key nobody knows is refused in plain words', wrong_key)
if not hold('Check and connect, with a webhook of its own', connect):
    print(f'{len(red)} red. Without a connection nothing was sent.')
    sys.exit(1)
hold('the button for a test email', button)

mail = env['mail.mail'].create({
    'subject': f'Odoo live check {stamp}', 'body_html': '<p>A check of the app for Odoo.</p>', 'auto_delete': False,
    'email_from': 'Live check <live@example.com>', 'email_to': 'delivered' + HOST})
env.cr.commit()
line = log.browse()


def first():
    global line
    mail.send()
    line = log.search([('mail_mail_ref', '=', mail.id)])
    return mail.state == 'sent' and line.state == 'sent' and bool(line.galantis_id), (mail.state, line.galantis_id, mail.failure_reason)


def again(since, path):
    """The answer to the first try got lost, so nobody in Odoo knows that the email left."""
    before, count = line.galantis_id, len(calls)
    line.write({'state': 'unknown', 'galantis_id': False, 'key_since': fields.Datetime.now() - since})
    mail.state = 'outgoing'
    mail.send()
    new = calls[count:]
    return bool(before) and line.galantis_id == before and [one[:2] for one in new] == [path] and (path[0] == 'GET' or new[0][3]), (line.galantis_id, new)


hold('an email is queued', first)
hold('the same email again, after a lost answer, is the same one', lambda: again(timedelta(0), ('POST', '/messages')))
hold('two days later its tag finds it, and nothing is sent', lambda: again(timedelta(days=2), ('GET', '/messages')))

people = env['res.partner'].create([{'name': name, 'email': name + HOST} for name in ('delivered', 'bounced', 'suppressed')])
record = env['res.partner'].create({'name': 'A record with a chatter'})
env.cr.commit()
message = record.message_post(
    body='A check of the app for Odoo.', subject=f'Odoo live check {stamp}: the chatter', message_type='comment', subtype_xmlid='mail.mt_comment',
    partner_ids=people.ids, attachments=[('check.txt', b'A file of the live check.'), ('dot.png', PNG)], force_send=True)
env.cr.commit()  # Odoo sends it now
env.invalidate_all()
lines = {one.email.partition('@')[0]: one for one in log.search([('mail_message_id', '=', message.id)])}


def chatter():
    seen = {name: (one.state, one.galantis_id) for name, one in lines.items()}
    return {name: one.state for name, one in lines.items()} == {'delivered': 'sent', 'bounced': 'sent', 'suppressed': 'refused'}, seen


def refused():
    told = message.notification_ids.filtered(lambda one: one.res_partner_id == people[2])
    return told.notification_status == 'exception' and told.failure_reason == engine.WORDS['recipient_suppressed'], (told.notification_status, told.failure_reason)


def copies():
    """An email to three people. The API gives it to all of them or to nobody, so the app sends it again without the one it refuses."""
    count = len(calls)
    group.send()
    lines.update({one.email.partition('@')[0]: one for one in log.search([('mail_mail_ref', '=', group.id)])})
    posts = [one for one in calls[count:] if one[0] == 'POST']
    seen = {name: one.state for name, one in lines.items()}
    return seen == {'delivered': 'sent', 'suppressed': 'refused', 'bounced': 'sent'} and len(posts) == 2 and 'suppressed' + HOST in (group.failure_reason or ''), (seen, len(posts), group.failure_reason)


def reported():
    """A report names the message of one person. For somebody in cc the app asks the API whose it is."""
    session = type('Session', (), {'api': engine.Api(KEY)})()
    first = lines['delivered']
    copy = session.api.call('GET', f'/messages/{first.galantis_id}')['copies'][0]
    known = log._report(session, 'message.bounced', {'message_id': copy['id'], 'sent_with': first.galantis_id, 'recipient_role': copy['role'], 'bounce': 'permanent'})
    one = lines['bounced']
    return known and one.state == 'bounced' and one.galantis_id == copy['id'] and first.state == 'sent', (one.state, one.reason, calls[-1][:3])


def disconnect():
    env['res.config.settings'].create({}).action_galantis_engine_disconnect()
    return calls[-1][0] == 'DELETE' and calls[-1][2] == 204 and not servers._galantis_engine_server(), calls[-1][:3]


hold('a message in the chatter with two files goes to two of three people', chatter)
hold('the chatter says why the suppressed one got nothing', refused)
group = env['mail.mail'].create({
    'subject': f'Odoo live check {stamp}: copies', 'body_html': '<p>A check of the app for Odoo.</p>', 'auto_delete': False,
    'email_from': 'Live check <live@example.com>', 'email_to': f'delivered{HOST}, suppressed{HOST}', 'email_cc': f'bounced{HOST}'})
env.cr.commit()
hold('one email to three people goes again without the one that is refused', copies)
hold('the app finds whose message a report about a copy is', reported)
hold('Disconnect takes the webhook away', disconnect)
if bare:
    print('not run  the headers of an email (References, X-Odoo-Objects): this environment keeps none, so each email went without them')
print(f'{len(red)} red' if red else 'All green. Not in here: a report that the API brings itself, so whether an email arrives, and a sender on a domain of your own.')
sys.exit(1 if red else 0)
