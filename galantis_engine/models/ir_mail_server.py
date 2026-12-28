import ipaddress
import secrets
import uuid
from urllib.parse import urlsplit

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.base.models.ir_mail_server import MailDeliveryException

from .. import engine

EVENTS = ['message.delivered', 'message.bounced', 'message.complained', 'message.failed', 'message.refused']


class GalantisSession:
    """Stands where Odoo keeps its SMTP connection, and hands each email to the API."""

    def __init__(self, server, smtp_from):
        self.env = server.env
        self.server = server
        self.api = engine.Api(server.smtp_pass)
        # Odoo reads these three to write the sender and the text of a failure
        self.mail_server_name = server.name
        self.from_filter = server.from_filter
        self.smtp_from = smtp_from
        self.refused = {}  # {mail.mail id: [why somebody got nothing]}

    def send_message(self, message, smtp_from, smtp_to_list):
        self.env['galantis.engine.email'].sudo()._deliver(self, message, smtp_to_list)

    def quit(self):
        self.api.close()

    close = quit


class IrMail_Server(models.Model):
    _inherit = 'ir.mail_server'

    # When the app goes, the server goes on by SMTP: host, port, username and key are filled in for that.
    smtp_authentication = fields.Selection(
        selection_add=[('galantis', 'Galantis Engine')], ondelete={'galantis': 'set default'})
    galantis_engine_sandbox = fields.Boolean('Test mode', readonly=True, copy=False)
    galantis_engine_checked = fields.Datetime('Last check', readonly=True, copy=False)
    galantis_engine_webhook = fields.Char(readonly=True, copy=False, groups='base.group_system')
    galantis_engine_token = fields.Char(readonly=True, copy=False, groups='base.group_system')
    galantis_engine_secret = fields.Char(readonly=True, copy=False, groups='base.group_system')
    galantis_engine_reports = fields.Char('Reports', readonly=True, copy=False)

    def _compute_smtp_authentication_info(self):
        ours = self.filtered(lambda server: server.smtp_authentication == 'galantis')
        ours.smtp_authentication_info = _("Made by the app Galantis Engine. Change the key under Settings, Galantis Engine.")
        super(IrMail_Server, self - ours)._compute_smtp_authentication_info()

    @api.onchange('smtp_encryption')
    def _onchange_encryption(self):
        if self.smtp_authentication != 'galantis':
            super()._onchange_encryption()

    @api.model
    def _galantis_engine_server(self):
        return self.sudo().search([('smtp_authentication', '=', 'galantis')], limit=1)

    # ------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------

    def _connect__(self, host=None, port=None, user=None, password=None, encryption=None,  # noqa: PLW3201
                   smtp_from=None, ssl_certificate=None, ssl_private_key=None, smtp_debug=False,
                   mail_server_id=None, allow_archived=False):
        if not self._disable_send() and (mail_server_id or not host):
            if mail_server_id:
                server, sender = self.sudo().browse(mail_server_id), smtp_from
            else:
                server, sender = self.sudo()._find_mail_server(smtp_from)
            if server and server.smtp_authentication == 'galantis':
                if mail_server_id:
                    self._check_forced_mail_server(server, allow_archived, smtp_from)
                return GalantisSession(server, sender)
        return super()._connect__(
            host=host, port=port, user=user, password=password, encryption=encryption, smtp_from=smtp_from,
            ssl_certificate=ssl_certificate, ssl_private_key=ssl_private_key, smtp_debug=smtp_debug,
            mail_server_id=mail_server_id, allow_archived=allow_archived)

    @api.model
    def send_email(self, message, *args, **kwargs):
        try:
            return super().send_email(message, *args, **kwargs)
        except MailDeliveryException as error:
            if isinstance(error.__context__, engine.Refusal):
                # the sentence for the person alone, without the names of a server and an exception before it
                raise MailDeliveryException(str(error.__context__)) from None
            raise

    def _find_mail_server(self, email_from, mail_servers=None):
        servers = self.sudo().search([]) if mail_servers is None else mail_servers
        testing = servers.filtered(lambda server: server.active and server.smtp_authentication == 'galantis'
                                   and server.galantis_engine_sandbox)
        if testing:
            # a sandbox key promises that nobody gets an email, so none may leave by another server
            return testing[0], email_from
        return super()._find_mail_server(email_from, mail_servers)

    @api.model
    def _get_max_email_size(self):
        """In MB, with the files in base64. Above it Odoo puts a link to the file in the email."""
        size = super()._get_max_email_size()
        return min(size, 12.5) if self._galantis_engine_server() else size

    def test_smtp_connection(self, *args, **kwargs):
        ours = self.filtered(lambda server: server.smtp_authentication == 'galantis')
        if not ours:
            return super().test_smtp_connection(*args, **kwargs)
        return self._galantis_engine_connect(ours[0].sudo().smtp_pass, ours[0].from_filter)

    # ------------------------------------------------------------
    # Setting up
    # ------------------------------------------------------------

    @api.model
    def _galantis_engine_connect(self, key, domain=''):
        """Checks a key and makes the mail server for it. Says in plain words what is wrong, and changes nothing then."""
        key = ''.join((key or '').split())
        if not key:
            raise UserError(_("Paste your API key first. You find it in the console of Galantis Engine, under API keys."))
        api_ = engine.Api(key)
        try:
            who = api_.call('GET', '/auth/credential')
            scopes = who.get('scopes') or []
            if 'messages:send' not in scopes:
                raise UserError(_("This key can't send email. Make a key with Full access in the console of Galantis Engine."))
            sandbox = who.get('environment') == 'sandbox'
            domains = self._galantis_engine_domains(api_, scopes, sandbox, domain)
        except engine.Refusal as refusal:
            if refusal.unknown:
                raise UserError(_("Odoo can't reach Galantis Engine. Ask whoever runs your Odoo server to allow HTTPS to api.engine.galantis.com, then try again.")) from None
            raise UserError(str(refusal)) from None
        finally:
            api_.close()

        server = self.sudo().with_context(active_test=False).search([('smtp_authentication', '=', 'galantis')], limit=1)
        values = {
            'name': 'Galantis Engine',
            'active': True,
            'smtp_authentication': 'galantis',
            'smtp_host': 'smtp.engine.galantis.com',
            'smtp_port': 465,
            'smtp_encryption': 'ssl_strict',
            'smtp_user': 'transactional',
            'smtp_pass': key,
            'from_filter': ','.join(domains),
            'galantis_engine_sandbox': sandbox,
            'galantis_engine_checked': fields.Datetime.now(),
        }
        if server:
            if server.smtp_pass != key:
                server._galantis_engine_drop_webhook()
            server.write(values)
        else:
            first = self.sudo().search([], order='sequence', limit=1)
            server = self.sudo().create({**values, 'sequence': first.sequence - 1 if first else 10})
        server._galantis_engine_make_webhook(scopes)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Galantis Engine is connected"),
                'message': _("Test mode is on: Odoo works as always, and nobody gets an email.") if sandbox
                else _("Odoo now sends its email from %s.", ', '.join(domains)),
                'type': 'warning' if sandbox else 'success',
                'next': {'type': 'ir.actions.act_window_close'},  # fills the form again
            },
        }

    def _galantis_engine_domains(self, api_, scopes, sandbox, typed):
        """The verified domains of the project. A key that can only send may not read them: then the typed one counts."""
        typed = [one.strip().lower().rpartition('@')[2] for one in (typed or '').split(',') if one.strip()]
        own = self.env.company.alias_domain_id.name or (self.env.company.email or '').rpartition('@')[2]
        if sandbox:
            # a sandbox has no domain, and the API refuses its key those of the project
            return typed or [own.lower() or 'yourcompany.com']
        if 'sender_identities:read' not in scopes:
            if not typed:
                raise UserError(_("This key can only send, so it can't tell which domain is yours. Type your domain in the field below the key, such as yourcompany.com."))
            return typed
        found = api_.call('GET', '/sending-domains').get('data') or []
        ready = [one['domain_ascii'] for one in found if one['status'] == 'verified']
        if not ready:
            if found:
                raise UserError(_("Your key is right, and %s isn't verified yet. Open Domains in the console of Galantis Engine, add the DNS records it shows, then press this button again.", found[0]['domain']))
            raise UserError(_("Your key is right. Now add your domain: open Domains in the console of Galantis Engine, then press this button again."))
        # the domain that Odoo writes from comes first: it is the one a foreign sender gets
        return sorted(ready, key=lambda one: one != own.lower())

    def _galantis_engine_public_url(self):
        """The address of this Odoo, where somebody outside can reach it."""
        url = urlsplit(self.get_base_url() or '')
        host = url.hostname or ''
        try:
            public = ipaddress.ip_address(host).is_global
        except ValueError:
            public = '.' in host and not host.endswith(('.local', '.localhost', '.internal', '.lan', '.test'))
        return f'https://{url.netloc}' if url.scheme == 'https' and public else ''

    def _galantis_engine_make_webhook(self, scopes):
        """Asks for a report about each email. The app also works without it."""
        self.ensure_one()
        base = self._galantis_engine_public_url()
        if not {'webhooks:manage', 'messages:read'} <= set(scopes):
            self._galantis_engine_drop_webhook()
            self.galantis_engine_reports = _("This key can only send. With a key that has Full access, Odoo also shows whether an email arrived.")
            return
        if not base:
            self._galantis_engine_drop_webhook()
            self.galantis_engine_reports = _("Your Odoo has no public https address, so reports can't come in. Look in the console of Galantis Engine to see whether an email arrived.")
            return
        token = self.galantis_engine_token or secrets.token_urlsafe(24)
        url = f'{base}/galantis_engine/webhook/{token}'
        api_ = engine.Api(self.smtp_pass)
        try:
            if self.galantis_engine_webhook:
                try:
                    held = api_.call('GET', f'/webhook-endpoints/{self.galantis_engine_webhook}')
                    if held['url'] == url and held['state'] == 'active' and set(EVENTS) <= set(held['event_names']):
                        self.galantis_engine_reports = False
                        return
                except engine.Refusal as refusal:
                    if refusal.unknown:
                        raise
                self._galantis_engine_drop_webhook()
            body = {'url': url, 'description': 'Odoo', 'event_names': EVENTS}
            try:
                made = api_.call('POST', '/webhook-endpoints', body, key=str(uuid.uuid4()))
            except engine.Refusal as refusal:
                if refusal.code != 'webhook_url_already_registered' or not refusal.subject:
                    raise
                # the address holds a random word of ours, so this is an endpoint of this Odoo whose secret is lost
                api_.call('DELETE', f'/webhook-endpoints/{refusal.subject}', key=str(uuid.uuid4()))
                made = api_.call('POST', '/webhook-endpoints', body, key=str(uuid.uuid4()))
        except engine.Refusal as refusal:
            why = _("Your project has no room for one more webhook. Delete one in the console of Galantis Engine.") \
                if refusal.code == 'limit_reached' else str(refusal)
            self.galantis_engine_reports = _("Emails go out. Reports on them don't come in: %s", why)
            return
        finally:
            api_.close()
        self.write({
            'galantis_engine_webhook': made['endpoint']['id'],
            'galantis_engine_secret': made['secret'],
            'galantis_engine_token': token,
            'galantis_engine_reports': False,
        })

    def _galantis_engine_drop_webhook(self):
        for server in self.filtered('galantis_engine_webhook'):
            api_ = engine.Api(server.smtp_pass)
            try:
                api_.call('DELETE', f'/webhook-endpoints/{server.galantis_engine_webhook}', key=str(uuid.uuid4()), tries=1)
            except engine.Refusal:
                pass  # the key ended, and its webhook with it
            finally:
                api_.close()
        self.write({'galantis_engine_webhook': False, 'galantis_engine_secret': False})
