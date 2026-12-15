# -*- coding: utf-8 -*-
from functools import lru_cache
from os.path import join
from urllib.parse import quote
import yaml

try:
    from yaml import CLoader as Loader
except ImportError:
    from yaml import Loader

from django.conf import settings
from django.db.utils import IntegrityError
from django.utils import timezone

import requests
from requests_oauthlib import OAuth2Session
from osmcha.changeset import Analyse, ChangesetList

from ..users.utils import fetch_osm_user_roles, get_or_create_osm_user
from .models import Changeset, SuspicionReasons, Import


@lru_cache(maxsize=None)
def _osm_user_roles_cached(uid):
    """Per-process cache of an author's OSM roles. The fetcher runs fetch_latest in a fresh process
    each cycle, so this cache is effectively scoped to a single ingestion run."""
    return tuple(fetch_osm_user_roles(uid))


def auto_good_by_role(changeset):
    """EDATOS-5816. During ingestion, auto-mark a changeset as 'good' when its AUTHOR holds one of
    OSMCHA_AUTOGOOD_OSM_ROLES (e.g. ADMINISTRADOR->administrator, TECNICO_DIFUSION->moderator). The
    review is attributed to the author themselves. Applies even to is_suspect changesets; never
    overrides an existing review (manual or prior auto-good).
    """
    autogood_roles = {
        r.strip().lower() for r in settings.OSMCHA_AUTOGOOD_OSM_ROLES if r.strip()
    }
    if not autogood_roles or changeset.checked or not changeset.uid:
        return
    roles = set(_osm_user_roles_cached(str(changeset.uid)))
    if not (autogood_roles & roles):
        return
    changeset.checked = True
    changeset.harmful = False
    changeset.check_user = get_or_create_osm_user(changeset.uid, changeset.user)
    changeset.check_date = timezone.now()
    changeset.save(
        update_fields=["checked", "harmful", "check_user", "check_date"]
    )
    print("{} auto-marked as good (trusted author role)".format(changeset.id))


def create_changeset(changeset_id):
    """Analyse and create the changeset in the database."""
    ch = Analyse(changeset_id)
    ch.full_analysis()

    # remove suspicion_reasons
    ch_dict = ch.get_dict()
    ch_dict.pop("suspicion_reasons")

    # remove bbox field if it is not a valid geometry
    if ch.bbox == "GEOMETRYCOLLECTION EMPTY":
        ch_dict.pop("bbox")

    # save changeset.
    changeset, created = Changeset.objects.update_or_create(
        id=ch_dict["id"], defaults=ch_dict
    )

    if ch.suspicion_reasons:
        for reason in ch.suspicion_reasons:
            reason, created = SuspicionReasons.objects.get_or_create(name=reason)
            reason.changesets.add(changeset)

    # EDATOS-5816: auto-approve changesets authored by trusted roles (admin/moderator).
    auto_good_by_role(changeset)

    print("{c[id]} created".format(c=ch_dict))
    return changeset


def get_filter_changeset_file(url, geojson_filter=settings.CHANGESETS_FILTER):
    """Filter changesets from a replication file by the area defined in the
    GeoJSON file.
    """
    cl = ChangesetList(url, geojson_filter)
    for c in cl.changesets:
        print("Creating changeset {}".format(c["id"]))
        try:
            create_changeset(c["id"])
        except IntegrityError as e:
            print("IntegrityError when importing {}.".format(c["id"]))
            print(e)


def format_url(n):
    """Return the URL of a replication file."""
    n = "{num:0{width}}".format(num=n, width=9)
    return join(
        settings.OSM_PLANET_BASE_URL, n[0:3], n[3:6], "%s.osm.gz" % n[6:]
    )


def import_replications(start, end):
    """Recieves a start and an end number, and import each replication file in
    this interval.
    """
    # EDATOS-5941: the range is recorded as each file completes, not upfront, so a failure mid-range
    # (timeout, container restart) is retried by the next fetch_latest instead of skipped for good.
    record = None
    for n in range(start, end + 1):
        url = format_url(n)
        print("Importing {}".format(url))
        get_filter_changeset_file(url)
        if record is None:
            record = Import(start=start, end=n)
        else:
            record.end = n
        record.save()


def get_last_replication_id():
    """Get the id of the last replication file available on Planet OSM."""
    # EDATOS-5941: bounded and checked, so a stalled or failing feed raises instead of hanging the loop.
    response = requests.get(
        "{}state.yaml".format(settings.OSM_PLANET_BASE_URL),
        headers=settings.OSM_API_USER_AGENT,
        timeout=60,
    )
    response.raise_for_status()
    state = response.content
    state = yaml.load(state, Loader)
    return state.get("sequence")


def fetch_latest():
    """Function to import all the replication files since the last import or the
    last 1000.
    FIXME: define error in except line
    """
    try:
        last_import = Import.objects.all().order_by("-end")[0].end
    except:
        last_import = None

    sequence = get_last_replication_id()

    if last_import:
        start = last_import + 1
    else:
        # EDATOS-5926: a new feed starts at 1; a negative start 404s on every run until sequence 1001.
        start = max(sequence - 1000, 1)
    print(
        "Importing replications from %d to %d"
        % (
            start,
            sequence,
        )
    )
    import_replications(start, sequence)


class ChangesetCommentAPI(object):
    """Class that allows us to publish comments in changesets on the
    OpenStreetMap website.
    """

    def __init__(self, user, changeset_id):
        self.changeset_id = changeset_id
        user_token = user.social_auth.all().first().extra_data
        user_token['token_type'] = 'Bearer'
        self.client = OAuth2Session(
            settings.SOCIAL_AUTH_OPENSTREETMAP_OAUTH2_KEY,
            token=user_token,
        )
        self.url = "{}/api/0.6/changeset/{}/comment/".format(
            settings.OSM_SERVER_URL, changeset_id
        )

    def post_comment(self, message=None):
        """Post comment to changeset."""
        response = self.client.request(
            "POST",
            self.url,
            headers=settings.OSM_API_USER_AGENT,
            data="text={}".format(quote(message)).encode("utf-8"),
            client_id=settings.SOCIAL_AUTH_OPENSTREETMAP_OAUTH2_KEY,
            client_secret=settings.SOCIAL_AUTH_OPENSTREETMAP_OAUTH2_SECRET,
        )
        if response.status_code == 200:
            print(
                "Comment in the changeset {} posted successfully.".format(
                    self.changeset_id
                )
            )
            return {"success": True}
        else:
            print(
                """Some error occurred and it wasn't possible to post the
                comment to the changeset {}.""".format(
                    self.changeset_id
                )
            )
            return {"success": False}
