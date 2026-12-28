# Galantis Engine for Odoo

Sends the email of Odoo through [Galantis Engine](https://www.galantis.com/engine) from your own domain, and shows in the chatter whether it arrived. For Odoo 19 (branch `19.0`) and Odoo 20 (branch `20.0`). It needs no other package.

## Set it up

1. Verify your domain in the [console of Galantis Engine](https://console.engine.galantis.com), and make an API key with Full access.
2. Put the folder `galantis_engine` in your addons folder and install the app.
3. Open Settings, General Settings, Galantis Engine. Paste the key and press "Check and connect".

## How it works

- **Sending.** The app adds one kind of mail server to `ir.mail_server`. `_connect__` hands Odoo an object with `send_message()` that calls `POST /messages`, in place of an SMTP connection. The choice of the sender, the queue, templates and followers stay Odoo's own.
- **People.** Odoo writes the other followers in `To`. Each email names only the people who get it, so Reply all goes to the sender, and Odoo tells the followers. Several addresses in one email go as `to` and `cc`.
- **Answers.** Galantis Engine writes its own `Message-ID`. The one of Odoo travels in `References`, and Odoo finds the record through it. When that header is longer than 500 characters the oldest ids go first.
- **Never twice.** The `Idempotency-Key` is made of the `Message-Id`, the people and the number of the try. It stays the same as long as nobody knows how a try ended, and is a new one after a refusal. After 23 hours the app looks the email up by its tag before it sends it again.
- **Reports.** The app makes a webhook at `/galantis_engine/webhook/<random word>` and checks the signature of each call. That needs a public `https` address in `web.base.url` and a key with Full access. A server with several databases needs a `dbfilter` that picks one by its host name. Without reports the app still sends, and the settings say so.
- **Kinds.** Emails of users, invitations and password links are `authentication`, the rest is `transactional`. Inherit `_galantis_engine_category()` of `mail.mail` to change one.
- **Mailings.** An email of Email Marketing, or one with `List-Unsubscribe`, never goes through this server. Choose another one as Dedicated Server.
- **Large files.** Odoo puts a link in the email when its files are larger than about 9 MB together.
- **Uninstall.** Our mail server is switched off, and Odoo sends with the next outgoing mail server it has.

The key is stored in the mail server, where only administrators can read it, as every mail password in Odoo.

## Tests

    odoo -d test -i galantis_engine --test-tags /galantis_engine --stop-after-init

## License

MIT
