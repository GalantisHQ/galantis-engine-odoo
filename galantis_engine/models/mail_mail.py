from odoo import models

from .. import engine

# Where a login code, an invitation or a password link comes from
SIGN_IN = {'res.users', 'portal.wizard.user', 'auth_totp.device', 'auth.passkey.key'}


class MailMail(models.Model):
    _inherit = 'mail.mail'

    def _galantis_engine_is_mailing(self):
        """A mailing goes to many people who may say no to it. The digest of Odoo goes to a user of this database."""
        self.ensure_one()
        if 'mailing_id' in self._fields and self.sudo().mailing_id:
            return True
        return 'List-Unsubscribe' in str(self.headers or '') and self.model != 'digest.digest' \
            and '/digest/' not in str(self.headers)

    def _galantis_engine_category(self):
        """What the email is for. Inherit this to give an email of your own module its category."""
        self.ensure_one()
        # Odoo writes a password link without the name of a model
        link = not self.model and any(page in (self.body_html or '') for page in ('/web/reset_password?', '/web/signup?'))
        return 'authentication' if link or self.model in SIGN_IN else 'transactional'

    def _filter_mail_mail_servers(self, mail_servers):
        """Mailings stay with the mail server that Odoo already has."""
        servers = super()._filter_mail_mail_servers(mail_servers)
        ours = servers.filtered(lambda server: server.smtp_authentication == 'galantis')
        if ours and any(mail.mail_server_id not in ours and mail._galantis_engine_is_mailing() for mail in self):
            return servers - ours
        return servers

    def _prepare_outgoing_list(self, mail_server=False, **kwargs):
        """Tells our session which email it holds. The session takes this header out again."""
        results = super()._prepare_outgoing_list(mail_server=mail_server, **kwargs)
        if mail_server and mail_server.sudo().smtp_authentication == 'galantis':
            category = 'mailing' if self._galantis_engine_is_mailing() else self._galantis_engine_category()
            for index, email in enumerate(results):
                partner = email.get('partner_id')
                last = int(index == len(results) - 1)
                email['headers'] = {
                    **email['headers'],
                    engine.INFO: f"{self.id};{self.mail_message_id.id};{partner.id if partner else 0};{category};{last}",
                }
        return results

    def _postprocess_sent_message(self, success_pids, success_emails, failure_reason=False, failure_type=None):
        emails = self.env['galantis.engine.email'].sudo().search([('mail_mail_ref', 'in', self.ids)])
        result = super()._postprocess_sent_message(
            success_pids, success_emails, failure_reason=failure_reason, failure_type=failure_type)
        emails.exists()._show_in_chatter()
        return result
