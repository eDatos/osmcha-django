# -*- coding: utf-8 -*-
from django.conf import settings

from social_core.exceptions import AuthForbidden
from social_django.models import UserSocialAuth

import requests


def _osm_roles(response):
    """Return the lower-cased OSM roles of the authenticated user. The OSM social backend
    returns the `/api/0.6/user/details.json` user object as `response`, which always includes
    a `roles` array (e.g. ["moderator", "administrator"]).
    """
    if not isinstance(response, dict):
        return []
    return [str(role).lower() for role in (response.get('roles') or [])]


def enforce_osm_access(backend, response, *args, **kwargs):
    """social_auth pipeline step (EDATOS-5806). OSMCha access is granted via the OSM roles that
    the CAS->OSM mapping produces: ADMINISTRADOR->administrator, TECNICO_PRODUCCION->moderator.
    A user without any of OSMCHA_ACCESS_OSM_ROLES (i.e. a GESTOR) is denied access to OSMCha.
    Runs before the user is created so denied users are never provisioned.
    """
    if backend.name != 'openstreetmap-oauth2':
        return

    access_roles = {r.strip().lower() for r in settings.OSMCHA_ACCESS_OSM_ROLES if r.strip()}
    # An empty OSMCHA_ACCESS_OSM_ROLES disables the gate (legacy / non-CAS deployments).
    if not access_roles:
        return
    if not access_roles.intersection(_osm_roles(response)):
        raise AuthForbidden(backend)


def apply_osm_admin_role(backend, user, response, *args, **kwargs):
    """social_auth pipeline step (EDATOS-5806). Reconcile Django staff/superuser from the OSM
    role: a user with OSMCHA_ADMIN_OSM_ROLE (administrator, i.e. CAS ADMINISTRADOR) becomes an
    OSMCha admin; otherwise they are a regular reviewer.
    """
    if backend.name != 'openstreetmap-oauth2' or user is None:
        return

    admin_role = settings.OSMCHA_ADMIN_OSM_ROLE.strip().lower()
    # An empty OSMCHA_ADMIN_OSM_ROLE disables automatic admin elevation.
    if not admin_role:
        return

    is_admin = admin_role in _osm_roles(response)
    if user.is_staff != is_admin or user.is_superuser != is_admin:
        user.is_staff = is_admin
        user.is_superuser = is_admin
        user.save(update_fields=['is_staff', 'is_superuser'])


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
