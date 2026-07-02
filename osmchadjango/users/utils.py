# -*- coding: utf-8 -*-
import logging

from django.conf import settings

from social_django.models import UserSocialAuth

import requests

logger = logging.getLogger(__name__)


def fetch_osm_roles(access_token):
    """EDATOS-5806: Return the authenticated user's OSM roles (lower-cased). The social_core OSM
    backend's user_data drops the roles, so we read them straight from the OSM user details API with
    the OAuth access token (server-side call, so it uses the internal OSM_SERVER_URL).
    """
    url = f"{settings.OSM_SERVER_URL}/api/0.6/user/details.json"
    headers = {"Authorization": f"Bearer {access_token}", **settings.OSM_API_USER_AGENT}
    try:
        data = requests.get(url, headers=headers, timeout=15).json()
        roles = data.get("user", {}).get("roles", [])
    except (requests.RequestException, ValueError) as error:
        # EDATOS-5806: fail closed: on a fetch error we return no roles, so access is denied. Log it so a
        # legitimate user wrongly denied by a transient OSM API error can be diagnosed.
        logger.warning("fetch_osm_roles: could not read OSM roles from %s: %s", url, error)
        roles = []
    return [str(role).lower() for role in (roles or [])]


def osm_access_allowed(roles):
    """EDATOS-5806: OSMCha access requires one of OSMCHA_ACCESS_OSM_ROLES (the CAS->OSM mapping makes
    ADMINISTRADOR->administrator and TECNICO_DIFUSION->moderator; a TECNICO_PRODUCCION gets no OSM
    role and is therefore denied). An empty setting disables the gate (legacy / non-CAS deployments).
    """
    access_roles = {r.strip().lower() for r in settings.OSMCHA_ACCESS_OSM_ROLES if r.strip()}
    return (not access_roles) or bool(access_roles.intersection(roles))


def osm_is_admin(roles):
    """EDATOS-5806: True when the user holds OSMCHA_ADMIN_OSM_ROLE (administrator, i.e. CAS
    ADMINISTRADOR) -> OSMCha staff/superuser. An empty setting disables admin elevation.
    """
    admin_role = settings.OSMCHA_ADMIN_OSM_ROLE.strip().lower()
    return bool(admin_role) and admin_role in set(roles)


def save_real_username(backend, user, response, *args, **kwargs):
    """Function created to be part of the social_auth authentication pipeline.
    It records the real username of the OSM user in the name field of the User
    model.
    """
    if backend.name == 'openstreetmap-oauth2' and user.name != response.get('username'):
        user.name = response.get('username')
        user.save(update_fields=['name'])


def update_user_name(user):
    """Get the current username of an OSM user and update the name field of this
    user in our local database.
    """
    try:
        uid = user.social_auth.get(provider='openstreetmap-oauth2').uid
        url = f'{settings.OSM_SERVER_URL}/api/0.6/user/{uid}.json'
        data = requests.get(url, headers=settings.OSM_API_USER_AGENT).json()
        display_name = data['user']['display_name']
        if user.name != display_name:
            user.name = display_name
            user.save(update_fields=['name'])
            print('User with uid {} updated successfully.'.format(uid))
    except UserSocialAuth.DoesNotExist:
        print(
            'User {} does not have a social_auth instance.'.format(user.username)
            )
    except requests.exceptions.JSONDecodeError:
        print('It was not possible to update user with uid {}.'.format(uid))
