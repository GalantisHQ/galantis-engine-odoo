from . import controllers, models


def uninstall_hook(env):
    """Stop the reports about emails and switch our mail server off: Odoo sends with the next one it has."""
    servers = env['ir.mail_server'].sudo().with_context(active_test=False).search(
        [('smtp_authentication', '=', 'galantis')])
    servers._galantis_engine_drop_webhook()
    servers.write({'active': False})
