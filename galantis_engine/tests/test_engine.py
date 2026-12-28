import base64

from odoo.tests import BaseCase, tagged

from .. import engine
from ..controllers.main import signed

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')


@tagged('post_install', '-at_install')
class TestSignature(BaseCase):
    """The values that the documentation of Galantis Engine gives to test a check with."""
    secret = '0123456789abcdef' * 4
    delivery = '0b6f1c2e-5a34-4d7b-9c10-3e8f7a6b5c4d'
    header = 't=1766480400,v1=f4d5ceb333251e3a07d6d1ed25908bf884b6979fc77b462dd51e981921d18f2f'
    raw = (b'{"id":"0b6f1c2e-5a34-4d7b-9c10-3e8f7a6b5c4d","event":"webhook.test","version":1,"occurred_at":"2025-12-23T09:00:00Z",'
           b'"data":{"kind":"test","endpoint_id":"7d2a9e10-1b3c-4f5d-8e6f-0a1b2c3d4e5f","requested_at":"2025-12-23T09:00:00Z"}}')

    def test_signature(self):
        self.assertTrue(signed(self.secret, self.header, self.delivery, self.raw, now=1766480400))
        self.assertTrue(signed(self.secret, self.header.replace(',', ',v1=00,'), self.delivery, self.raw, now=1766480400), "one match of two is enough")
        self.assertFalse(signed(self.secret, self.header, self.delivery, self.raw, now=1766480701), "too old")
        self.assertFalse(signed(self.secret, self.header, self.delivery, self.raw + b' ', now=1766480400))
        self.assertFalse(signed('', self.header, self.delivery, self.raw, now=1766480400), "no secret, no yes")
        self.assertFalse(signed(self.secret, '', self.delivery, self.raw))
        self.assertFalse(signed(self.secret, 't=1766480400,v1=é', self.delivery, self.raw, now=1766480400))


@tagged('post_install', '-at_install')
class TestWords(BaseCase):
    def test_plain_words(self):
        """What only a programmer can use never reaches a screen."""
        refusal = engine.Refusal('new_rule', 'The name is wrong. Correct the field in `pointer`. Then send it again with a new Idempotency-Key.')
        self.assertEqual(str(refusal), 'The name is wrong.')

    def test_name(self):
        self.assertEqual(engine.with_name('Peeters, "Tom"', 't@x.be'), '"Peeters, \\"Tom\\"" <t@x.be>')
        self.assertEqual(engine.with_name('Zoë', 'z@x.be'), 'Zoë <z@x.be>')
