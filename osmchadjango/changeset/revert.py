# -*- coding: utf-8 -*-
"""EDATOS-5816 — best-effort revert of a changeset on the OWN OSM instance.

Reverting recreates, for each element the changeset touched, the state immediately *before* that
changeset, by opening a NEW changeset (on behalf of the reviewer) and uploading the inverse osmChange.

Elements that were modified by LATER changesets are detected via the element history and SKIPPED
(best-effort), so newer edits are never clobbered; the skipped elements (and the later changesets
that touched them) are reported back to the caller for the confirmation modal.

This is a pragmatic reverter: it handles tag/geometry/membership changes and create/delete/undelete,
ordering operations to respect node < way < relation dependencies and using ``if-unused`` on deletes.
Read endpoints (changeset download, element history) are public; the write (create/upload/close) uses
the reviewer's OSM OAuth2 token (scope ``write_api``), reusing the auth pattern of ChangesetCommentAPI.
"""
import logging
import xml.etree.ElementTree as ET

from django.conf import settings

import requests
from requests_oauthlib import OAuth2Session

from .models import Changeset

logger = logging.getLogger(__name__)

# Dependency ordering: create/undelete nodes before ways before relations; delete in reverse.
ELEMENT_ORDER = {"node": 0, "way": 1, "relation": 2}


class RevertError(Exception):
    """Raised when the revert cannot be carried out against the OSM API."""


def _api_url(path):
    return "{}/api/0.6/{}".format(settings.OSM_SERVER_URL.rstrip("/"), path)


def _get_json(path):
    resp = requests.get(
        _api_url(path), headers=settings.OSM_API_USER_AGENT, timeout=30
    )
    resp.raise_for_status()
    return resp.json()


def _get_text(path):
    resp = requests.get(
        _api_url(path), headers=settings.OSM_API_USER_AGENT, timeout=60
    )
    resp.raise_for_status()
    return resp.text


def changeset_elements(changeset_id):
    """Return the distinct (type, id) elements touched by the changeset, from its osmChange."""
    xml = _get_text("changeset/{}/download".format(changeset_id))
    root = ET.fromstring(xml)
    elements = []
    seen = set()
    for action in root:  # <create> / <modify> / <delete>
        for el in action:  # node / way / relation
            if el.tag not in ELEMENT_ORDER:
                continue
            key = (el.tag, el.get("id"))
            if key not in seen:
                seen.add(key)
                elements.append({"type": el.tag, "id": int(el.get("id"))})
    return elements


def _history(element_type, element_id):
    data = _get_json("{}/{}/history.json".format(element_type, element_id))
    return data.get("elements", [])


def _reverse_op(versions, vx, current):
    """Decide how to undo an element's change at version ``vx``.

    Returns ("delete", element_json) or ("modify", element_json), or None if undecidable.
    - changeset created the element (no previous version)  -> delete it
    - previous version was not visible (changeset undeleted) -> delete it
    - otherwise (modify or delete by the changeset)          -> restore the previous version
    """
    prev = versions.get(vx - 1)
    if prev is None:
        return ("delete", current)
    if not prev.get("visible", True):
        return ("delete", current)
    return ("modify", prev)


def analyze(changeset_id):
    """Inspect every element the changeset touched and classify it for revert.

    Returns {"elements": [...], "affected_changeset_ids": set(later changeset ids)}.
    """
    changeset_id = int(changeset_id)
    result = {"elements": [], "affected_changeset_ids": set()}
    for el in changeset_elements(changeset_id):
        history = _history(el["type"], el["id"])
        if not history:
            continue
        versions = {v["version"]: v for v in history}
        cs_versions = [v for v in history if v.get("changeset") == changeset_id]
        if not cs_versions:
            continue
        vx = max(v["version"] for v in cs_versions)
        current = max(history, key=lambda v: v["version"])
        later = [v for v in history if v["version"] > vx]
        conflict = len(later) > 0
        for v in later:
            if v.get("changeset"):
                result["affected_changeset_ids"].add(int(v["changeset"]))
        entry = {
            "type": el["type"],
            "id": el["id"],
            "version_in_cs": vx,
            "current_version": current["version"],
            "conflict": conflict,
        }
        if not conflict:
            entry["reverse"] = _reverse_op(versions, vx, current)
        result["elements"].append(entry)
    return result


def _build_element(parent, el_json, changeset_id, version, if_unused=False):
    e = ET.SubElement(parent, el_json["type"])
    e.set("id", str(el_json["id"]))
    e.set("version", str(version))
    e.set("changeset", str(changeset_id))
    if if_unused:
        e.set("if-unused", "true")
    if el_json["type"] == "node":
        if el_json.get("lat") is not None:
            e.set("lat", "{:.7f}".format(el_json["lat"]))
            e.set("lon", "{:.7f}".format(el_json["lon"]))
    elif el_json["type"] == "way":
        for ref in el_json.get("nodes", []):
            ET.SubElement(e, "nd", {"ref": str(ref)})
    elif el_json["type"] == "relation":
        for m in el_json.get("members", []):
            ET.SubElement(
                e,
                "member",
                {
                    "type": m["type"],
                    "ref": str(m["ref"]),
                    "role": m.get("role", ""),
                },
            )
    for k, v in (el_json.get("tags") or {}).items():
        ET.SubElement(e, "tag", {"k": k, "v": v})
    return e


def build_osmchange(analysis, new_changeset_id):
    """Build the inverse osmChange XML (string) for the non-conflicting elements.

    Returns (xml_string, reverted_elements). Modifies/undeletes are emitted node->way->relation;
    deletes are emitted relation->way->node (with ``if-unused`` so still-referenced elements are
    left in place instead of failing the whole upload).
    """
    revertible = [
        e for e in analysis["elements"] if not e["conflict"] and e.get("reverse")
    ]
    modifies = sorted(
        [e for e in revertible if e["reverse"][0] == "modify"],
        key=lambda e: ELEMENT_ORDER[e["type"]],
    )
    deletes = sorted(
        [e for e in revertible if e["reverse"][0] == "delete"],
        key=lambda e: -ELEMENT_ORDER[e["type"]],
    )

    osm_change = ET.Element(
        "osmChange", {"version": "0.6", "generator": "OSMCha-revert"}
    )
    reverted = []
    if modifies:
        modify = ET.SubElement(osm_change, "modify")
        for e in modifies:
            _build_element(
                modify, e["reverse"][1], new_changeset_id, e["current_version"]
            )
            reverted.append(e)
    if deletes:
        delete = ET.SubElement(osm_change, "delete")
        for e in deletes:
            _build_element(
                delete,
                e["reverse"][1],
                new_changeset_id,
                e["current_version"],
                if_unused=True,
            )
            reverted.append(e)
    return ET.tostring(osm_change, encoding="unicode"), reverted


class OSMWriteClient:
    """Authenticated OSM API client for the changeset create/upload/close lifecycle, using the
    reviewer's stored OSM OAuth2 token (same pattern as ChangesetCommentAPI)."""

    def __init__(self, user):
        social = user.social_auth.all().first()
        if social is None:
            raise RevertError("The reviewer has no OSM OAuth token to write with.")
        token = dict(social.extra_data)
        token["token_type"] = "Bearer"
        self.session = OAuth2Session(
            settings.SOCIAL_AUTH_OPENSTREETMAP_OAUTH2_KEY, token=token
        )

    def _request(self, method, path, data=None):
        body = data.encode("utf-8") if isinstance(data, str) else data
        resp = self.session.request(
            method,
            _api_url(path),
            data=body,
            headers={**settings.OSM_API_USER_AGENT, "Content-Type": "text/xml"},
            client_id=settings.SOCIAL_AUTH_OPENSTREETMAP_OAUTH2_KEY,
            client_secret=settings.SOCIAL_AUTH_OPENSTREETMAP_OAUTH2_SECRET,
            timeout=60,
        )
        if resp.status_code != 200:
            raise RevertError(
                "OSM {} {} -> {} {}".format(
                    method, path, resp.status_code, resp.text[:300]
                )
            )
        return resp.text

    def create_changeset(self, source_changeset_id):
        body = (
            "<osm><changeset>"
            '<tag k="created_by" v="OSMCha-revert"/>'
            '<tag k="comment" v="Revert of changeset #{0} (flagged as bad in OSMCha)"/>'
            '<tag k="revert:source" v="{0}"/>'
            "</changeset></osm>"
        ).format(source_changeset_id)
        return int(self._request("PUT", "changeset/create", body))

    def upload(self, changeset_id, osmchange_xml):
        return self._request(
            "POST", "changeset/{}/upload".format(changeset_id), osmchange_xml
        )

    def close(self, changeset_id):
        self._request("PUT", "changeset/{}/close".format(changeset_id))


def revert_changeset(user, changeset_id):
    """Best-effort revert. Returns {revert_changeset_id, reverted_count, skipped_conflicts}.

    Raises RevertError if the OSM write fails (the caller decides what to do with the review state).
    """
    analysis = analyze(changeset_id)
    skipped = [
        {"type": e["type"], "id": e["id"], "reason": "modified by a later changeset"}
        for e in analysis["elements"]
        if e["conflict"]
    ]
    revertible = [
        e for e in analysis["elements"] if not e["conflict"] and e.get("reverse")
    ]
    if not revertible:
        return {
            "revert_changeset_id": None,
            "reverted_count": 0,
            "skipped_conflicts": skipped,
        }

    client = OSMWriteClient(user)
    new_id = client.create_changeset(int(changeset_id))
    osmchange, reverted = build_osmchange(analysis, new_id)
    try:
        client.upload(new_id, osmchange)
    finally:
        # Always close the changeset we opened, even if the upload failed.
        try:
            client.close(new_id)
        except RevertError as close_error:
            logger.warning("could not close revert changeset %s: %s", new_id, close_error)
    return {
        "revert_changeset_id": new_id,
        "reverted_count": len(reverted),
        "skipped_conflicts": skipped,
    }


def revert_preview(changeset_id):
    """Compute the dry-run preview: how many elements would be reverted and which later changesets
    are affected (with their OSMCha review status)."""
    analysis = analyze(changeset_id)
    ids = analysis["affected_changeset_ids"]
    known = {c.id: c for c in Changeset.objects.filter(id__in=ids)} if ids else {}
    affected = []
    for cid in sorted(ids):
        c = known.get(cid)
        if c:
            affected.append(
                {
                    "id": c.id,
                    "user": c.user,
                    "checked": c.checked,
                    "harmful": c.harmful,
                }
            )
        else:
            # Not ingested into OSMCha yet -> treat as not reviewed.
            affected.append(
                {"id": cid, "user": "", "checked": False, "harmful": None}
            )
    conflicts = sum(1 for e in analysis["elements"] if e["conflict"])
    return {
        "affected_elements_count": len(analysis["elements"]),
        "can_fully_revert": conflicts == 0,
        "affected_changesets": affected,
    }
