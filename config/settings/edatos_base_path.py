# -*- coding: utf-8 -*-
# EDATOS-5941: Traefik strips OSMCha's path prefix, so Django must re-add it to its URLs, redirects,
# static files and cookies. Inert when OSMCHA_BASE_PATH is empty.
import environ

_env = environ.Env()

OSMCHA_BASE_PATH = _env("OSMCHA_BASE_PATH", default="").rstrip("/")
FORCE_SCRIPT_NAME = OSMCHA_BASE_PATH or None
STATIC_URL = f"{OSMCHA_BASE_PATH}/static/django/"
SESSION_COOKIE_PATH = OSMCHA_BASE_PATH or "/"
CSRF_COOKIE_PATH = OSMCHA_BASE_PATH or "/"
