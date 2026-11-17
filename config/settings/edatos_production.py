# -*- coding: utf-8 -*-
'''
EDATOS-5941: settings of the deployed (Swarm) OSMCha: upstream production plus our OSM backend, a
mandatory secret and the path prefix. Local keeps config.settings.edatos. See the meta-repo CLAUDE.md.
'''

from .production import *  # noqa

# No default: production.py's public fallback would boot silently with a known key.
SECRET_KEY = env("DJANGO_SECRET_KEY")

AUTHENTICATION_BACKENDS = [
    "osmchadjango.users.backends.EdatosOpenStreetMapOAuth2",
    "django.contrib.auth.backends.ModelBackend",
]

from .edatos_base_path import *  # noqa

# The in-container healthcheck has no X-Forwarded-Proto: no HTTPS redirect for it. Not anchored at the
# start: request.path carries the FORCE_SCRIPT_NAME prefix.
SECURE_REDIRECT_EXEMPT = [r"api/v1/health$"]
