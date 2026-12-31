{
    'name': 'Galantis Engine',
    'summary': 'Send every Odoo email from your own domain, and see in the chatter whether it arrived',
    'version': '1.0.2',
    'category': 'Productivity/Email',
    'author': 'Galantis Engine',
    'website': 'https://www.galantis.com/engine/odoo',
    'support': 'support@galantis.com',
    'license': 'Other OSI approved licence',
    'description': """
Sends the email of Odoo through Galantis Engine and shows in the chatter what became of it.

Email delivery from your own domain: every quotation email, invoice email, order confirmation, meeting
invitation, password link and login code. Each one is signed with DKIM for your domain.

Email status next to each message: delivered, bounced or reported as spam. When an email fails, the sign
next to the message turns red, and a click shows who did not get it. A bounced email puts the address on
the blacklist of Odoo. Every email stands in one email log.

No SMTP settings: paste one API key, and the app makes the outgoing mail server for you. It sends over
HTTPS, so it also works where a host blocks the ports of an SMTP server.

For transactional email. Mailings of Email Marketing keep the mail server you choose for them.

This app talks to an external service, Galantis Engine, of DigiFist BV in Belgium. It does so only after
an administrator saves an API key. For each email it sends the addresses, the subject, the text and the
files. Privacy policy: https://www.galantis.com/engine/legal/privacy-policy
""",
    'depends': ['mail'],
    'data': [
        'security/ir.model.access.csv',
        'views/galantis_engine_email_views.xml',
        'views/res_config_settings_views.xml',
    ],
    # The cover alone: from a longer list the store shows the first picture whose name ends in
    # "_screenshot" on the card of the app, in place of the cover.
    'images': ['static/description/cover.png'],
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
}
