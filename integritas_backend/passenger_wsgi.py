import os
import sys

# cPanel Passenger starts this file with the system Python; switch to the
# app's own virtualenv (Python 3.12) before Django is imported.
INTERP = os.environ.get('INTEGRITAS_PYTHON', os.path.expanduser('~/integritas-venv/bin/python3'))
if os.path.exists(INTERP) and os.path.realpath(sys.executable) != os.path.realpath(INTERP):
    os.execl(INTERP, INTERP, *sys.argv)

sys.path.insert(0, os.path.dirname(__file__))

from integritas_backend.wsgi import application  # noqa: E402
