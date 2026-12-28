import hashlib
from datetime import timedelta

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.tools import email_normalize

from .. import engine

DONE = ('sent', 'delivered', 'spam')
# A report can come late or twice. An email never goes back to an earlier state.
RANK = {'refused': 0, 'unknown': 0, 'sent': 1, 'failed': 2, 'delivered': 3, 'bounced': 4, 'spam': 5}

KEPT = ['email', 'subject', 'state', 'category', 'sandbox', 'mail_message_id', 'partner_id', 'mail_mail_ref', 'message_ref',
        'galantis_id', 'sent_with', 'key', 'key_since', 'attempt']


class GalantisEngineEmail(models.Model):
    """One email to one person, and what became of it. It also keeps an email from going out twice."""
    _name = 'galantis.engine.email'
    _description = 'Email sent through Galantis Engine'
    _order = 'id desc'
    _rec_name = 'email'

    email = fields.Char('To', required=True, readonly=True)
    subject = fields.Char(readonly=True)
    state = fields.Selection([
        ('sent', 'Sent'),
        ('delivered', 'Delivered'),
        ('bounced', 'Bounced'),
        ('spam', 'Reported as spam'),
        ('failed', 'Failed'),
        ('refused', 'Not sent'),
        ('unknown', 'No answer'),
    ], default='unknown', required=True, readonly=True)
    reason = fields.Char('Why', readonly=True)
    category = fields.Char('Kind', readonly=True)
    sandbox = fields.Boolean('Test', readonly=True)
    mail_message_id = fields.Many2one('mail.message', 'Message', ondelete='set null', readonly=True, index=True)
    partner_id = fields.Many2one('res.partner', 'Contact', ondelete='set null', readonly=True, index='btree_not_null')
    mail_mail_ref = fields.Integer(readonly=True, index=True)  # Odoo deletes the mail.mail once it left
    message_ref = fields.Char('Message-Id', readonly=True, index=True)
    galantis_id = fields.Char('Id at Galantis', readonly=True, index=True)
    sent_with = fields.Char(readonly=True, index=True)  # the id of the email this one is a copy of
    key = fields.Char(readonly=True, index=True)
    key_since = fields.Datetime(readonly=True)
    attempt = fields.Integer(readonly=True)

    _message_ref_email_unique = models.Constraint(
        'UNIQUE(message_ref, email)', 'One email goes to one person once.')

    @api.autovacuum
    def _gc_emails(self):
        self.search([('create_date', '<', fields.Datetime.now() - timedelta(days=90))], limit=10000).unlink()

    # ------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------

    @api.model
    def _deliver(self, session, message, people):
        """Sends one email of Odoo to the people that get it. Raises engine.Refusal with a sentence for the user."""
        mail_ref, message_id, partner_id, category, last = self._about(message)
        if category == 'mailing':
            raise engine.Refusal('mailing')
        rows = self._rows(message, people, {
            'mail_mail_ref': mail_ref,
            'mail_message_id': message_id,
            'partner_id': partner_id,
            'category': category,
            'subject': engine.one_line(message['Subject'])[:255] if category != 'authentication' else False,
        }, session.server.galantis_engine_sandbox)
        waiting = rows.filtered(lambda row: row.state not in DONE)
        refused = session.refused.setdefault(mail_ref, [])
        try:
            if waiting:
                self._send_group(session, message, waiting, category)
        except engine.Refusal as refusal:
            if not refusal.about_one:
                raise
            # Odoo stops at the first failure, and the people after this one would get nothing. So it hears at the end.
            refused.extend(f'{row.email}: {row.reason}' for row in rows if row.state == 'refused')
        if last and refused:
            session.refused.pop(mail_ref)
            raise engine.Refusal('somebody', ' '.join(refused))

    @api.model
    def _site(self):
        """A word for this database, so that the reports of another one are left alone."""
        uuid = self.env['ir.config_parameter'].sudo().search([('key', '=', 'database.uuid')], limit=1).value or ''
        return hashlib.sha256(uuid.encode()).hexdigest()[:16]

    @api.model
    def _about(self, message):
        about = message[engine.INFO]
        del message[engine.INFO]
        if not about:  # another app calls send_email() by itself
            return 0, False, False, 'transactional', True
        mail_ref, message_id, partner_id, category, last = str(about).split(';')
        message_id = self.env['mail.message'].browse(int(message_id)).exists().id
        return int(mail_ref), message_id, int(partner_id) or False, category, last == '1'

    @api.model
    def _rows(self, message, people, values, sandbox):
        ref = engine.one_line(message['Message-Id'])
        rows = self.browse()
        for person in dict.fromkeys(email_normalize(one) or one.lower() for one in people):
            row = self.search([('message_ref', '=', ref), ('email', '=', person)], limit=1) if ref else self.browse()
            if not row:
                row = self.create({**values, 'message_ref': ref or False, 'email': person, 'sandbox': sandbox})
            else:
                row.write({'mail_mail_ref': values['mail_mail_ref']})
                if row.sandbox != sandbox:  # a test reached nobody, so it doesn't count
                    row.write({'sandbox': sandbox, 'state': 'refused', 'attempt': row.attempt + 1})
            rows += row
        return rows

    def _send_group(self, session, message, rows, category):
        """One call. When one address of several is refused nobody gets the email, so it goes again without that one."""
        site = self._site()
        domains = [one.strip().lower() for one in (session.from_filter or '').split(',') if one.strip()]
        about_one = None
        while rows:
            # The key of the last try holds as long as nobody knows how that one ended. After a refusal a new one
            # is needed: the API answers an old key with the old refusal, also when the cause is solved.
            attempt = max(rows.mapped('attempt'))
            key = hashlib.sha256('|'.join([site, rows[0].message_ref or str(rows[0].id), *rows.mapped('email'), str(attempt)]).encode()).hexdigest()
            since = min(rows.mapped('key_since')) if all(row.state == 'unknown' and row.key == key for row in rows) else None
            pointer, body = '', {}
            try:
                if since and since < fields.Datetime.now() - timedelta(hours=23):
                    # the API forgets a key after a day, so a new call could send the email twice
                    if self._find_again(session, rows, key):
                        return
                    rows.attempt = attempt + 1
                    continue
                body = engine.build(message, rows.mapped('email'), category, domains, session.server.galantis_engine_sandbox,
                                    tags=[('odoo', site), ('odoo_mail', key[:32])])
                rows.write({'state': 'unknown', 'key': key, 'key_since': since or fields.Datetime.now(), 'reason': False})
                answer = session.api.call('POST', '/messages', body, key=key)
                if answer.get('status') != 'refused':
                    rows._accepted(answer['id'], answer.get('status'))
                    if about_one:
                        raise about_one
                    return
                refusal = engine.Refusal(answer['decision'].get('reason') or 'refused', answer['decision'].get('fix'))
                pointer = answer.get('refused_recipient') or '/to'
            except engine.Refusal as error:
                if error is about_one:
                    raise
                if error.unknown:
                    rows.write({'reason': str(error)})
                    raise
                if error.code == 'idempotency_key_reused':
                    if self._find_again(session, rows, key):
                        return
                    rows.attempt = attempt + 1
                    continue
                refusal, pointer = error, error.pointer
            rows.attempt = attempt + 1
            bad = rows._at(pointer, body) if refusal.about_one else rows
            bad.write({'state': 'refused', 'reason': str(refusal)})
            if not refusal.about_one:
                raise refusal
            about_one = refusal
            rows -= bad
        if about_one:
            raise about_one

    def _at(self, pointer, body):
        """The row of an address that the API names by its place, such as /cc/0."""
        place, _slash, index = pointer.strip('/').partition('/')
        if place in ('cc', 'bcc') and index.isdigit() and int(index) < len(body.get(place, [])):
            return self.filtered(lambda row: engine.goes_to(row.email, row.sandbox) == body[place][int(index)]) or self[:1]
        return self[:1]

    def _accepted(self, galantis_id, status='queued'):
        self.write({'state': 'sent', 'reason': False, 'sent_with': galantis_id})
        self[:1].galantis_id = galantis_id
        if status == 'waiting_for_approval':
            self.reason = _("It waits for a yes from an owner or admin in the console of Galantis Engine.")
        self._keep()

    def _keep(self):
        """An email that left can't be taken back, but Odoo can take back our line about it. It does so after every
        password link, and whenever something else goes wrong in the same request. Then the line is written again."""
        cr, registry = self.env.cr, self.env.registry
        kept = cr.postcommit.data.setdefault('galantis_engine_kept', [])
        first = not kept
        kept.extend(self.read(KEPT, load=False))

        def write_again():
            lines, kept[:] = kept[:], []
            with registry.cursor() as own_cr:
                emails = api.Environment(own_cr, SUPERUSER_ID, {})['galantis.engine.email']
                for line in lines:
                    line.pop('id')
                    row = emails.search([('message_ref', '=', line['message_ref']), ('email', '=', line['email'])], limit=1)
                    if row and RANK[row.state] >= RANK['sent']:
                        continue
                    for name in ('mail_message_id', 'partner_id'):
                        line[name] = emails[name].browse(line[name]).exists().id
                    row.write(line) if row else emails.create(line)

        if first:
            cr.postcommit.add(write_again)
            cr.postrollback.add(write_again)

    def _find_again(self, session, rows, key):
        """An email whose answer got lost: did it leave after all? Its tag tells."""
        try:
            found = session.api.call('GET', '/messages', params={'tag': f'odoo_mail:{key[:32]}'}).get('data') or []
        except engine.Refusal as refusal:
            if refusal.unknown:
                raise
            text = _("The answer to this email got lost, and this key can't look it up. See in the console of Galantis Engine whether it left.")
            rows.write({'state': 'unknown', 'reason': text})
            raise engine.Refusal('answer_lost', text) from None
        first = [one for one in found if one.get('recipient_role') in (None, 'to')]
        if first:
            rows._accepted(first[0]['id'])
        return bool(first)

    # ------------------------------------------------------------
    # What became of it
    # ------------------------------------------------------------

    @api.model
    def _report(self, session, event, data):
        """Handles one signed report. Answers False when it is about an email that this database doesn't know (yet)."""
        row = self.search([('galantis_id', '=', data['message_id'])], limit=1)
        tags = {tag['name']: tag['value'] for tag in data.get('tags') or []}
        if not row and tags.get('odoo_mail') and data.get('recipient_role') in (None, 'to'):
            row = self.search([('key', '=like', f"{tags['odoo_mail']}%")], order='id', limit=1)
        elif not row and data.get('sent_with'):
            copies = self.search([('sent_with', '=', data['sent_with'])])
            if copies:
                try:
                    # the address stands with the steps of a message, and not with the message itself
                    email = session.api.call('GET', f"/messages/{data['message_id']}/timeline", tries=1)['message']['to']
                except engine.Refusal:
                    return False
                row = copies.filtered(lambda one: engine.goes_to(one.email, one.sandbox) == (email or '').lower())[:1]
        if not row:
            return False
        state, reason, permanent = self._outcome(event, data)
        if RANK[state] > RANK[row.state]:
            row.write({'galantis_id': data['message_id'], 'state': state, 'reason': reason})
            if permanent:
                self.env['mail.blacklist'].sudo()._add(row.email, message=reason)
            row._show_in_chatter()
        return True

    @api.model
    def _outcome(self, event, data):
        if event == 'message.delivered':
            return 'delivered', False, False
        if event == 'message.bounced':
            if data.get('bounce') == 'permanent':
                return 'bounced', _("This address doesn't exist or takes no email. Correct it in the contact."), True
            return 'bounced', _("The mailbox didn't take the email now, for example because it is full. Send it again later."), False
        if event == 'message.complained':
            return 'spam', _("This person reported your email as spam, and gets no more email from you."), True
        why = data.get('failure') or data.get('reason') or {}
        refusal = engine.Refusal(why.get('code') or 'failed', why.get('message'))
        return 'failed', str(refusal), False

    def _show_in_chatter(self):
        """Puts the state of each email on the envelope of its message."""
        reports = bool(self.env['ir.mail_server']._galantis_engine_server().galantis_engine_webhook)
        messages = self.env['mail.message']
        for row in self.filtered('mail_message_id'):
            shown = {
                # Odoo writes "Delivered" as soon as a server took an email. With reports on the way it is "Sent" first.
                'sent': ('pending' if reports else 'sent', False),
                'delivered': ('sent', False),
                'bounced': ('bounce', 'mail_bounce'),
                'spam': ('exception', 'mail_spam'),
                'failed': ('exception', 'unknown'),
                'refused': ('exception', 'unknown'),
                'unknown': ('exception', 'mail_smtp'),
            }[row.state]
            notifications = self.env['mail.notification'].sudo().search([
                ('mail_message_id', '=', row.mail_message_id.id),
                ('notification_type', '=', 'email'),
                '|', ('res_partner_id', '=', row.partner_id.id or -1), ('mail_email_address', '=', row.email),
            ])
            if notifications:
                notifications.write({
                    'notification_status': shown[0], 'failure_type': shown[1], 'failure_reason': row.reason or ''})
                messages |= row.mail_message_id
        messages.sudo().filtered(lambda message: message._is_thread_message())._notify_message_notification_update()

    def action_open_record(self):
        self.ensure_one()
        message = self.mail_message_id
        if not message.model or not message.res_id:
            return False
        return {'type': 'ir.actions.act_window', 'res_model': message.model, 'res_id': message.res_id, 'views': [(False, 'form')]}
