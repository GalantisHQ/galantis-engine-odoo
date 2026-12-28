"""The app against the real API, on a test environment, with a sandbox key. Not part of the tests of the app.

    GALANTIS_TEST_KEY=... GALANTIS_TEST_API=https://<host of a test environment> python3 live/run.py

It starts an Odoo of its own in Docker, installs the app, and does there what a person does (inside.py). It stops
before that when the key is not a sandbox key, refuses the address of production, writes only to the sandbox's own
recipients, takes its webhook and its containers away again, and never prints the key.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
APP = HERE.parent / 'galantis_engine'
# Odoo 19 and 20 name the file with the rights differently, and each branch of this repository holds its own.
ODOO = 'odoo:20.0-20261223' if (APP / 'security/ir.access.csv').exists() else 'odoo:19.0-20261223'
POSTGRES = 'postgres:17-alpine'
NAME = f'gl-live-odoo-{os.getpid()}'

key = os.environ.get('GALANTIS_TEST_KEY', '')
api = urlsplit(os.environ.get('GALANTIS_TEST_API', ''))
if not key or not api.hostname:
    sys.exit('Set GALANTIS_TEST_KEY to a sandbox key, and GALANTIS_TEST_API to the address of a test environment.')
if re.search(r'(^|\.)galantis\.com$', api.hostname) and not re.search(r'(^|-|\.)(dev|staging)\.', api.hostname):
    sys.exit('This is the address of production. Name a test environment.')


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None  # the key would travel to an address that nobody gave


# Asked before anything starts. The app asks it again when it connects.
asked = urllib.request.Request(f'{api.scheme}://{api.netloc}/api/v1/auth/credential', headers={'Authorization': f'Bearer {key}', 'Accept': 'application/json', 'User-Agent': 'odoo-galantis-engine-live'})
try:
    with urllib.request.build_opener(Stay).open(asked, timeout=20) as answer:
        environment = json.load(answer).get('environment')
except urllib.error.HTTPError as error:
    sys.exit(f'The key did not get in: {error.code}. Nothing was sent.')
except urllib.error.URLError as error:
    sys.exit(f'The API was not reached: {error.reason}. Nothing was sent.')
if environment != 'sandbox':
    sys.exit(f'The key is a {environment} key. This check sends with a sandbox key alone.')

# Inside a container this machine has another name.
host = api.netloc.replace(api.hostname, 'host.docker.internal') if api.hostname in ('127.0.0.1', 'localhost') else api.netloc
# The key goes in by the name of its variable, so it stands in no list of processes.
inside = {**os.environ, 'GALANTIS_TEST_API': f'{api.scheme}://{host}', 'HOST': '127.0.0.1', 'USER': 'odoo', 'PASSWORD': 'odoo'}


def odoo(*command, script=None, minutes=5):
    return subprocess.run(
        ['docker', 'run', '--rm', '-i', '--name', NAME, '--network', f'container:{NAME}-db', '-v', f'{APP}:/mnt/extra-addons/galantis_engine:ro',
         *(part for name in ('GALANTIS_TEST_KEY', 'GALANTIS_TEST_API', 'HOST', 'USER', 'PASSWORD') for part in ('-e', name)),
         ODOO, 'odoo', *command], env=inside, input=script, capture_output=True, text=True, timeout=minutes * 60)


signal.signal(signal.SIGTERM, lambda *_: sys.exit('stopped'))
ended = 1
try:
    subprocess.run(['docker', 'run', '-d', '--rm', '--name', f'{NAME}-db', '-e', 'POSTGRES_USER=odoo', '-e', 'POSTGRES_PASSWORD=odoo',
                    '-e', 'POSTGRES_DB=postgres', POSTGRES], check=True, capture_output=True, text=True)
    time.sleep(3)  # the image of Odoo waits for the database too, and not for its first restart
    made = odoo('-d', 'live', '-i', 'galantis_engine', '--stop-after-init', '--no-http', '--log-level=error')
    if made.returncode:
        print(f'RED    install the app in {ODOO}: {made.stderr.strip()[-250:]}'.replace(key, '(key)'))
    else:
        print(f'green  install the app in {ODOO}: ok')
        done = odoo('shell', '-d', 'live', '--no-http', '--log-level=critical', script=(HERE / 'inside.py').read_text())
        print(done.stdout.replace(key, '(key)').strip())
        if done.returncode and 'RED' not in done.stdout:
            print(f'RED    the run broke off: {done.stderr.strip()[-250:]}'.replace(key, '(key)'))
        ended = 1 if done.returncode else 0
except subprocess.CalledProcessError as error:
    print(f'RED    start a database: {error.stderr.strip()[-250:]}')
except (subprocess.TimeoutExpired, FileNotFoundError) as error:
    print(f'RED    Docker: {error.__class__.__name__}')
finally:
    subprocess.run(['docker', 'rm', '-f', NAME, f'{NAME}-db'], capture_output=True)
sys.exit(ended)
