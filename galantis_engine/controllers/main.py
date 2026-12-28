import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from odoo import http
from odoo.http import request

from ..models.ir_mail_server import GalantisSession

_logger = logging.getLogger(__name__)


def signed(secret, header, delivery, raw, now=None):
    """Whether Galantis Engine sent this: HMAC-SHA256 of "<t>.<delivery id>.<body>", at most five minutes old."""
    parts = [part.partition('=') for part in (header or '').split(',')]
    at = next((value for name, _eq, value in parts if name.strip() == 't'), '')
    if not secret or not at.isdigit() or abs((now or time.time()) - int(at)) > 300:
        return False
    right = hmac.new(secret.encode(), f'{at}.{delivery}.'.encode() + raw, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(right.encode(), value.strip().encode()) for name, _eq, value in parts if name.strip() == 'v1')


class GalantisEngine(http.Controller):

    @http.route('/galantis_engine/webhook/<string:token>', type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def webhook(self, token, **_kwargs):
        server = request.env['ir.mail_server'].sudo().search([
            ('smtp_authentication', '=', 'galantis'), ('galantis_engine_token', '=', token)], limit=1)
        raw = request.httprequest.get_data()
        headers = request.httprequest.headers
        if not server or not signed(server.galantis_engine_secret, headers.get('Galantis-Signature'),
                                    headers.get('Galantis-Delivery-Id', ''), raw):
            return request.make_response('', status=401)
        event = json.loads(raw)
        data = event.get('data') or {}
        if not str(event.get('event', '')).startswith('message.') or not data.get('message_id'):
            return request.make_response('')  # a test, or something new
        session = GalantisSession(server, None)
        emails = request.env['galantis.engine.email'].sudo()
        try:
            known = emails._report(session, event['event'], data)
        finally:
            session.quit()
        if not known and {'name': 'odoo', 'value': emails._site()} in (data.get('tags') or []):
            # The report can be faster than the end of our own transaction. Then it has to come again in a minute.
            at = datetime.fromisoformat(event['occurred_at'].replace('Z', '+00:00'))
            if datetime.now(timezone.utc) - at < timedelta(minutes=30):
                return request.make_response('', status=503)
        return request.make_response('')
