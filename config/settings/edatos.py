# -*- coding: utf-8 -*-
'''
Custom-OSM configurations: the development settings, minus the auth backends that do not
belong in this deployment. See CLAUDE.md, "Authentication via CAS".
'''

from .local import *  # noqa

# EDATOS-5926: the only way into OSMCha is OAuth2 against the OSM (with CAS behind it), so the API
# must not advertise an HTTP Basic challenge — a browser answers it with its native login dialog.
REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES'] = (
    'rest_framework.authentication.TokenAuthentication',
    )

# EDATOS-5941: the same path prefix handling as the deployed settings (to validate it locally).
from .edatos_base_path import *  # noqa
