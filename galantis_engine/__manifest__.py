{
    'name': 'Galantis Engine',
    'summary': 'Send every Odoo email from your own domain, and see in the chatter whether it arrived',
    'version': '1.0.0',
    'category': 'Productivity/Email',
    'author': 'Galantis',
    'website': 'https://www.galantis.com/engine/odoo',
    'support': 'support@galantis.com',
    'license': 'Other OSI approved licence',
    'description': """
Sends the email of Odoo through Galantis Engine and shows in the chatter what became of it.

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
    'images': [
        'static/description/cover.png',
        'static/description/settings_screenshot.png',
        'static/description/chatter_screenshot.png',
        'static/description/log_screenshot.png',
    ],
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
}
