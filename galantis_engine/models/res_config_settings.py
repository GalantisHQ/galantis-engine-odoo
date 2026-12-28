from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    galantis_engine_key = fields.Char('API key')
    galantis_engine_domain = fields.Char('Your domain')
    galantis_engine_connected = fields.Boolean(compute='_compute_galantis_engine')
    galantis_engine_sandbox = fields.Boolean(compute='_compute_galantis_engine')
    galantis_engine_hint = fields.Char(compute='_compute_galantis_engine')
    galantis_engine_from = fields.Char(compute='_compute_galantis_engine')
    galantis_engine_reports = fields.Char(compute='_compute_galantis_engine')
    galantis_engine_mailings = fields.Char(compute='_compute_galantis_engine')

    @api.depends('company_id')
    def _compute_galantis_engine(self):
        server = self.env['ir.mail_server']._galantis_engine_server()
        mailings = False
        if server and 'mailing.mailing' in self.env:
            other = self.env['ir.mail_server'].sudo().search([('id', '!=', server.id)], limit=1)
            mailings = _("Mailings of Email Marketing go through your other mail server.") if other \
                else _("Mailings of Email Marketing need a mail server of their own. Add one under Outgoing Email Servers.")
        for settings in self:
            settings.galantis_engine_connected = bool(server)
            settings.galantis_engine_sandbox = server.galantis_engine_sandbox
            settings.galantis_engine_hint = _("The key that ends in %s", server.smtp_pass[-4:]) if server.smtp_pass else ''
            settings.galantis_engine_from = (server.from_filter or '').replace(',', ', ')
            settings.galantis_engine_reports = server.galantis_engine_reports
            settings.galantis_engine_mailings = mailings

    def set_values(self):
        super().set_values()
        if self.galantis_engine_key:
            self.env['ir.mail_server']._galantis_engine_connect(self.galantis_engine_key, self.galantis_engine_domain)

    def action_galantis_engine_connect(self):
        """Checks the key that was typed, or else the one we have."""
        server = self.env['ir.mail_server']._galantis_engine_server()
        done = self.env['ir.mail_server']._galantis_engine_connect(
            self.galantis_engine_key or server.smtp_pass, self.galantis_engine_domain or server.from_filter)
        self.galantis_engine_key = False  # the mail server holds it now
        return done

    def action_galantis_engine_test(self):
        user = self.env.user
        if not user.email:
            raise UserError(_("Fill in your own email address first: your name at the top right, My Profile."))
        mail = self.env['mail.mail'].sudo().create({
            'subject': _("A test from Odoo"),
            'body_html': '<p>%s</p>' % _("It works. Odoo sends its email through Galantis Engine."),
            'email_from': user.company_id.email_formatted or user.email_formatted,
            'email_to': user.email,
            'mail_server_id': self.env['ir.mail_server']._galantis_engine_server().id,
        })
        mail.send(raise_exception=True)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'message': _("The test email is on its way to %s.", user.email)}}

    def action_galantis_engine_disconnect(self):
        """Odoo goes back to the mail server it had."""
        server = self.env['ir.mail_server']._galantis_engine_server()
        server._galantis_engine_drop_webhook()
        server.write({'active': False, 'smtp_pass': False})
        return {'type': 'ir.actions.client', 'tag': 'reload'}
