from django.conf import settings
from social_core.backends.openstreetmap_oauth2 import OpenStreetMapOAuth2

_OSM_HOSTS = ("https://api.openstreetmap.org", "https://www.openstreetmap.org")


class EdatosOpenStreetMapOAuth2(OpenStreetMapOAuth2):
    """EDATOS-5941: social_core's OSM backend against our own OSM (settings.OSM_SERVER_URL), replacing the
    sed over site-packages that the local override still does. Same `name`, so the views find it."""

    def authorization_url(self):
        return self._own_osm(super().authorization_url())

    def access_token_url(self):
        return self._own_osm(super().access_token_url())

    def request(self, url, *args, **kwargs):
        return super().request(self._own_osm(url), *args, **kwargs)

    @staticmethod
    def _own_osm(url):
        for host in _OSM_HOSTS:
            if url.startswith(host):
                return settings.OSM_SERVER_URL.rstrip("/") + url[len(host):]
        return url
