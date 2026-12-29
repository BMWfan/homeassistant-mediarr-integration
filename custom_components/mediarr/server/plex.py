"""Plex integration for Mediarr using TMDB images."""
import logging
import xml.etree.ElementTree as ET
import aiohttp
import re
import async_timeout
import voluptuous as vol
import aiofiles
from typing import Any
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse, urlunsplit
from time import monotonic
from homeassistant.const import CONF_TOKEN, CONF_URL
import homeassistant.helpers.config_validation as cv
from ..common.const import CONF_MAX_ITEMS, DEFAULT_MAX_ITEMS
from ..common.tmdb_sensor import TMDBMediaSensor
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)


def _normalize_base_url(url: str) -> str:
    """Normalize Plex base URL and add default scheme when omitted."""
    value = str(url or "").strip()
    if not value:
        return value
    if not value.startswith(("http://", "https://")):
        value = f"http://{value}"
    parsed = urlparse(value)
    # Query strings and fragments are never part of a Plex base route.  In
    # particular, this prevents credentials copied into an endpoint URL from
    # being sent or exposed as request URL data.
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _resolve_ha_plex_connection(hass, entry_id: str | None = None) -> dict[str, Any] | None:
    """Resolve URL/token from an existing Home Assistant Plex config entry."""
    entries = hass.config_entries.async_entries("plex")
    if not entries:
        return None

    selected_entry = None
    if entry_id:
        selected_entry = hass.config_entries.async_get_entry(entry_id)
        if not selected_entry or selected_entry.domain != "plex":
            return None
    else:
        selected_entry = entries[0]

    server_config = selected_entry.data.get("server_config") or {}
    base_url = _normalize_base_url(server_config.get("url") or selected_entry.data.get("url"))
    token = str(server_config.get("token") or selected_entry.data.get("token") or "").strip()
    verify_ssl = bool(
        server_config.get("verify_ssl", selected_entry.data.get("verify_ssl", True))
    )
    if not base_url or not token:
        return None

    return {
        "entry_id": selected_entry.entry_id,
        "url": base_url,
        "token": token,
        "verify_ssl": verify_ssl,
        "connections": server_config.get("connections") or selected_entry.data.get("connections") or [],
        "server_identity": server_config.get("server_identity") or selected_entry.data.get("server_identity") or "",
    }


def _resolve_connection_config(hass, config: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve effective Plex connection config (HA Plex auth or manual)."""
    auth_method = str(config.get("auth_method") or "").strip()
    use_ha_plex = bool(config.get("use_ha_plex"))

    if auth_method == "home_assistant_plex" or use_ha_plex:
        resolved = _resolve_ha_plex_connection(
            hass,
            str(config.get("plex_entry_id") or "").strip() or None,
        )
        if resolved:
            return resolved

    manual_url = _normalize_base_url(config.get(CONF_URL) or "")
    manual_token = str(config.get(CONF_TOKEN) or "").strip()
    verify_ssl = bool(config.get("verify_ssl", True))
    if not manual_url or not manual_token:
        return None

    return {
        "entry_id": None,
        "url": manual_url,
        "token": manual_token,
        "verify_ssl": verify_ssl,
        "connections": config.get("connections") or config.get("plex_connections") or [],
        "server_identity": config.get("server_identity") or config.get("machine_identifier") or "",
    }


def _extract_ip_candidate_from_host(hostname: str | None) -> str | None:
    """Extract an IPv4 candidate from dash-encoded Plex hostnames."""
    host = str(hostname or "").strip().lower()
    if not host:
        return None
    first_label = host.split(".", 1)[0]
    if not re.fullmatch(r"\d{1,3}(?:-\d{1,3}){3}", first_label):
        return None
    octets = first_label.split("-")
    try:
        if any(not (0 <= int(octet) <= 255) for octet in octets):
            return None
    except ValueError:
        return None
    return ".".join(octets)


def _build_candidate_urls(base_url: str, verify_ssl: bool) -> list[tuple[str, bool]]:
    """Build candidate Plex URLs with resilient local-IP fallback."""
    candidates: list[tuple[str, bool]] = []

    def _add(url: str, ssl_flag: bool) -> None:
        normalized = _normalize_base_url(url)
        if not normalized:
            return
        item = (normalized, bool(ssl_flag))
        if item not in candidates:
            candidates.append(item)

    parsed = urlparse(base_url)
    _add(base_url, verify_ssl)

    if parsed.hostname and not parsed.port:
        _add(f"{parsed.scheme}://{parsed.hostname}:32400", verify_ssl)

    ip_candidate = _extract_ip_candidate_from_host(parsed.hostname)
    if ip_candidate:
        port = parsed.port or 32400
        # Direct LAN fallback for environments where *.plex.direct DNS is unavailable.
        _add(f"http://{ip_candidate}:{port}", False)
        _add(f"https://{ip_candidate}:{port}", False)

    return candidates


def _plex_routes(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return ordered, configured Plex routes without putting secrets in URLs."""
    base_url = _normalize_base_url(config.get(CONF_URL) or config.get("url") or "")
    verify_ssl = bool(config.get("verify_ssl", True))
    configured = config.get("connections") or config.get("plex_connections") or []
    routes = []
    if isinstance(configured, list):
        for connection in configured:
            if not isinstance(connection, dict):
                continue
            preferred = connection.get("uri") or connection.get("url") or ""
            if connection.get("local") and connection.get("is_plex_direct") and connection.get("address_uri"):
                preferred = connection["address_uri"]
            url = _normalize_base_url(preferred)
            if not url or not url.startswith(("http://", "https://")):
                continue
            routes.append({
                "url": url,
                "verify_ssl": bool(connection.get("verify_ssl", url.startswith("https://"))),
                "local": bool(connection.get("local")),
                "relay": bool(connection.get("relay")),
                "direct": bool(connection.get("is_plex_direct")) or ".plex.direct" in url.lower(),
            })
    for url, ssl_flag in _build_candidate_urls(base_url, verify_ssl):
        routes.append({
            "url": url,
            "verify_ssl": ssl_flag,
            "local": url.startswith("http://") and not ".plex.direct" in url.lower(),
            "relay": False,
            "direct": ".plex.direct" in url.lower() or url.startswith("https://"),
        })
    unique = {}
    for route in routes:
        unique.setdefault(route["url"], route)
    return sorted(
        unique.values(),
        key=lambda route: (
            not route["local"],
            route["relay"],
            not route["direct"],
            route["url"],
        ),
    )


class PlexRouteClient:
    """Authenticated Plex requests with identity-bound route failover."""

    def __init__(self, session, token: str, config: dict[str, Any]):
        self.session = session
        self.token = token
        self.routes = _plex_routes(config)
        self.expected_identity = str(
            config.get("server_identity") or config.get("machine_identifier") or ""
        ).strip()

    @staticmethod
    def _identity(payload):
        if isinstance(payload, dict):
            container = payload.get("MediaContainer")
            if isinstance(container, dict):
                return str(container.get("machineIdentifier") or "")
            return str(payload.get("machineIdentifier") or "")
        try:
            root = ET.fromstring(payload)
        except (ET.ParseError, TypeError):
            return ""
        return str(root.get("machineIdentifier") or "")

    async def _verified(self, route):
        headers = {"Accept": "application/json"}
        started = monotonic()
        try:
            async with self.session.get(
                route["url"] + "/identity", headers=headers,
                ssl=None if route["verify_ssl"] else False,
                allow_redirects=False, timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("Plex route identity rejected (%s ms, status %s)", int((monotonic()-started)*1000), response.status)
                    return False
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    payload = await response.text()
                identity = self._identity(payload)
                if self.expected_identity and identity != self.expected_identity:
                    _LOGGER.warning("Plex route identity mismatch; route skipped")
                    return False
                if identity and not self.expected_identity:
                    # A manually configured endpoint establishes the server identity
                    # before any alternate route is sent the credential.
                    self.expected_identity = identity
                return bool(identity or not self.expected_identity)
        except (aiohttp.ClientError, TimeoutError, ValueError, ET.ParseError):
            _LOGGER.debug("Plex route identity probe failed (%s ms)", int((monotonic()-started)*1000))
            return False

    async def fetch(self, path: str, *, accept="application/json", kind="json"):
        """Fetch from the first currently verified route, retrying in priority order."""
        last_error = None
        for route in self.routes:
            if not await self._verified(route):
                continue
            started = monotonic()
            try:
                async with self.session.get(
                    route["url"] + path,
                    headers={"Accept": accept, "X-Plex-Token": self.token},
                    ssl=None if route["verify_ssl"] else False,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as response:
                    if response.status != 200:
                        last_error = RuntimeError(f"Plex response status {response.status}")
                        continue
                    self.last_content_type = str(getattr(response, "content_type", "") or "")
                    if kind == "text":
                        value = await response.text()
                    elif kind == "bytes":
                        value = await response.read()
                    else:
                        value = await response.json(content_type=None)
                    _LOGGER.debug("Plex route request succeeded (%s ms)", int((monotonic()-started)*1000))
                    return value, route
            except (aiohttp.ClientError, TimeoutError, ValueError) as error:
                last_error = error
                _LOGGER.debug("Plex route request failed (%s ms)", int((monotonic()-started)*1000))
        raise last_error or RuntimeError("No verified Plex route available")

PLEX_SCHEMA = {
    vol.Required(CONF_TOKEN): cv.string,
    vol.Required('tmdb_api_key'): cv.string,
    vol.Required(CONF_URL): cv.url,
    vol.Optional(CONF_MAX_ITEMS, default=DEFAULT_MAX_ITEMS): cv.positive_int,
    vol.Optional('language', default='en'): cv.string,  # Language parameter
}

class PlexMediarrSensor(TMDBMediaSensor):
    """Representation of a Plex recently added sensor using TMDB images."""

    def __init__(self, hass, session, config, sections):
        """Initialize the sensor."""
        super().__init__(session, config['tmdb_api_key'], config.get('language', 'en'))
        self.hass = hass  # Add hass reference
        self._base_url = _normalize_base_url(config[CONF_URL])
        self._token = config[CONF_TOKEN]
        self._verify_ssl = bool(config.get("verify_ssl", True))
        self._max_items = config[CONF_MAX_ITEMS]
        self._name = "Plex Mediarr"
        self._sections = sections
        self._session = session
        self._state = 0
        self._attributes = {'data': []}
        self._available = True
        self._current_item_ids = set()  # For tracking current items
        self._route_client = PlexRouteClient(session, self._token, config)

    @property
    def name(self):
        """Return the name of the sensor."""
        return self._name

    @property
    def unique_id(self):
        """Return a unique ID for the sensor."""
        return "plex_mediarr"

    @property
    def available(self):
        """Return True if entity is available."""
        return self._available

    @property
    def state(self):
        """Return the state of the sensor."""
        return self._state

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        return self._attributes
    
    async def _enhanced_tmdb_search(self, title, year=None, media_type='movie'):
        """Enhanced TMDB search with multiple strategies."""
        
        
        # Try exact match first
        tmdb_id = await self._search_tmdb(title, year, media_type)
        if tmdb_id:
            return tmdb_id
            
        # Try without year suffix in title
        title_no_year = re.sub(r'\s*\(\d{4}\)\s*$', '', title).strip()
        if title_no_year != title:
            tmdb_id = await self._search_tmdb(title_no_year, year, media_type)
            if tmdb_id:
                return tmdb_id
        
        # Try removing any text in parentheses
        title_no_parens = re.sub(r'\s*\([^)]*\)\s*', ' ', title).strip()
        if title_no_parens != title and title_no_parens != title_no_year:
            tmdb_id = await self._search_tmdb(title_no_parens, year, media_type)
            if tmdb_id:
                return tmdb_id
        
        # Try first part of title (before colon)
        if ':' in title:
            first_part = title.split(':', 1)[0].strip()
            if len(first_part) > 3:  # Avoid too short titles
                tmdb_id = await self._search_tmdb(first_part, year, media_type)
                if tmdb_id:
                    return tmdb_id
        
        return None

    def _format_added_date(self, timestamp):
        """Format the added date from Unix timestamp."""
        try:
            if timestamp:
                dt = datetime.fromtimestamp(int(timestamp))
                return dt.strftime("%Y-%m-%d")
        except Exception as err:
            _LOGGER.error("Error formatting date: %s", err)
        return ""

    async def _fetch_recently_added(self, section_id):
        """Fetch recently added items from a Plex section."""
        try:
            async with async_timeout.timeout(10):
                xml_content, _route = await self._route_client.fetch(
                    f"/library/sections/{section_id}/recentlyAdded",
                    accept="application/xml", kind="text",
                )
                tree = ET.fromstring(xml_content)
                _LOGGER.debug("Found %d items in Plex section %s", len(tree.findall('.//Video')), section_id)
                return tree
        except Exception as err:
            _LOGGER.error("Error fetching recently added: %s", err)
            return None
    async def _download_and_cache_image(self, url, item_id, image_type):
        """Download and cache an image from Plex."""
        file_name = f"plex_{item_id}_{image_type}.jpg"
        cache_dir = Path(self.hass.config.path("www/mediarr/cache"))
        cached_path = cache_dir / file_name

        if await self.hass.async_add_executor_job(cached_path.exists):
            return f"/local/mediarr/cache/{file_name}"

        try:
            async with async_timeout.timeout(10):
                path = urlparse(url).path if url.startswith(('http://', 'https://')) else url
                content, _route = await self._route_client.fetch(path, accept="image/*", kind="bytes")
                await self.hass.async_add_executor_job(lambda: cache_dir.mkdir(parents=True, exist_ok=True))
                async with aiofiles.open(cached_path, 'wb') as f:
                    await f.write(content)
                _LOGGER.debug("Successfully cached image for %s: %s", item_id, image_type)
                return f"/local/mediarr/cache/{file_name}"
            return None
        except Exception as err:
            _LOGGER.error("Error caching image %s for %s: %s", image_type, item_id, err)
            return None

    async def _clean_unused_images(self, current_ids):
        """Clean up cached images that aren't in the current item list."""
        try:
            cache_dir = Path(self.hass.config.path("www/mediarr/cache"))
            if not await self.hass.async_add_executor_job(cache_dir.exists):
                return

            def _do_cleanup():
                for image_file in cache_dir.glob("plex_*.jpg"):
                    item_id = image_file.stem.split('_')[1]
                    if item_id not in current_ids:
                        try:
                            image_file.unlink()
                            _LOGGER.debug("Removed unused image: %s", image_file.name)
                        except Exception as err:
                            _LOGGER.error("Error removing image %s: %s", image_file.name, err)

            await self.hass.async_add_executor_job(_do_cleanup)
        except Exception as err:
            _LOGGER.error("Error cleaning cached images: %s", err)

    async def _get_plex_images(self, item, item_id, is_show=False):
        """Get and cache images from Plex."""
        try:
            if is_show:
                thumb = item.get('grandparentThumb')
                art = item.get('grandparentArt')
            else:
                thumb = item.get('thumb')
                art = item.get('art')
            
            poster_url = backdrop_url = main_backdrop_url = None
            
            # Ensure full URL works with both HTTP and HTTPS
            def _ensure_full_url(partial_url):
                if partial_url:
                    if not partial_url.startswith(('http://', 'https://')):
                        return partial_url
                    return partial_url
                return None
            
            if thumb:
                full_thumb_url = _ensure_full_url(thumb)
                poster_url = await self._download_and_cache_image(full_thumb_url, item_id, "poster")
            
            if art:
                full_art_url = _ensure_full_url(art)
                backdrop_url = await self._download_and_cache_image(full_art_url, item_id, "backdrop")
                main_backdrop_url = backdrop_url
            
            return poster_url, backdrop_url, main_backdrop_url
        except Exception as err:
            _LOGGER.error("Error getting Plex images: %s", err)
            return None, None, None

    async def _process_item(self, item):
        """Process a single Plex item and get TMDB images."""
        try:
            added_at = item.get('addedAt', '0')
            added_date = self._format_added_date(added_at)
            is_episode = item.get('type') == 'episode'
            item_id = item.get('ratingKey', '')  # Use Plex rating key as unique ID
            
            # Episode keys identify a single episode, never its series.
            key = item.get('grandparentRatingKey', '') if is_episode else item_id
            identity = {}
            if item.get('type') in ('movie', 'episode') and re.fullmatch(r'[1-9][0-9]{0,18}', key):
                identity = {'plex_id': key, 'media_type': 'tv' if is_episode else 'movie'}

            # Keep track of item IDs for cache cleaning
            if item_id:
                self._current_item_ids.add(item_id)
                
            # Default empty images to None for cleaner handling
            poster_url = backdrop_url = main_backdrop_url = None
            
            if is_episode:
                show_title = item.get('grandparentTitle', '')
                tmdb_id = None
                
                # Try to get TMDB ID from Guid tags
                guid_list = item.findall('.//Guid')
                for guid in guid_list:
                    guid_str = guid.get('id', '')
                    if 'themoviedb://' in guid_str:
                        tmdb_id = guid_str.split('themoviedb://')[1].split('?')[0]
                        break
                
                # First, try getting local (Plex/Jellyfin) images
                local_poster, local_backdrop, local_main = await self._get_plex_images(item, item_id, is_show=True)
                poster_url = local_poster
                backdrop_url = local_backdrop
                main_backdrop_url = local_main
                
                # Only if no local images, try TMDB
                if not poster_url or not backdrop_url or not main_backdrop_url:
                    if not tmdb_id:
                        tmdb_id = await self._enhanced_tmdb_search(show_title, None, 'tv')
                    
                    if tmdb_id:
                        try:
                            tmdb_poster, tmdb_backdrop, tmdb_main = await self._get_tmdb_images(tmdb_id, 'tv')
                            
                            # Use TMDB images only for missing local images
                            if not poster_url and tmdb_poster:
                                poster_url = tmdb_poster
                            if not backdrop_url and tmdb_backdrop:
                                backdrop_url = tmdb_backdrop
                            if not main_backdrop_url and tmdb_main:
                                main_backdrop_url = tmdb_main
                        except Exception as err:
                            _LOGGER.error("Error getting TMDB images for %s: %s", show_title, err)

                return {
                    **identity,
                    'title': str(show_title)[:100],
                    'episode': str(item.get('title', ''))[:100],
                    'release': self._format_date(item.get('originallyAvailableAt', '')),
                    'added': added_date,
                    'number': f"S{int(item.get('parentIndex', 0)):02d}E{int(item.get('index', 0)):02d}",
                    'runtime': str(int(item.get('duration', 0)) // 60000),
                    'genres': ', '.join(str(genre.get('tag', '')) for genre in item.findall('.//Genre'))[:50],
                    'poster': str(poster_url or ""),
                    'fanart': str(main_backdrop_url or backdrop_url or ""),
                    'banner': str(backdrop_url or ""),
                    'flag': 1,
                    'added_at': added_at
                }
            else:
                title = str(item.get('title', ''))
                year = item.get('year')
                
                tmdb_id = None
                guid_list = item.findall('.//Guid')
                for guid in guid_list:
                    guid_str = guid.get('id', '')
                    if 'themoviedb://' in guid_str:
                        tmdb_id = guid_str.split('themoviedb://')[1].split('?')[0]
                        break

                # First, try getting local (Plex) images
                local_poster, local_backdrop, local_main = await self._get_plex_images(item, item_id)
                poster_url = local_poster
                backdrop_url = local_backdrop
                main_backdrop_url = local_main
                
                # Only if no local images, try TMDB
                if not poster_url or not backdrop_url or not main_backdrop_url:
                    if not tmdb_id:
                        tmdb_id = await self._enhanced_tmdb_search(title, year, 'movie')

                    if tmdb_id:
                        try:
                            tmdb_poster, tmdb_backdrop, tmdb_main = await self._get_tmdb_images(tmdb_id, 'movie')
                            
                            # Use TMDB images only for missing local images
                            if not poster_url and tmdb_poster:
                                poster_url = tmdb_poster
                            if not backdrop_url and tmdb_backdrop:
                                backdrop_url = tmdb_backdrop
                            if not main_backdrop_url and tmdb_main:
                                main_backdrop_url = tmdb_main
                        except Exception as err:
                            _LOGGER.error("Error getting TMDB images for %s: %s", title, err)

                summary = str(item.get('summary', 'N/A'))
                if len(summary) > 97:
                    summary = summary[:97] + '...'

                return {
                    **identity,
                    'title': title[:100],
                    'episode': summary,
                    'release': self._format_date(item.get('originallyAvailableAt', '')),
                    'added': added_date,
                    'number': str(year or ''),
                    'runtime': str(int(item.get('duration', 0)) // 60000),
                    'genres': ', '.join(str(genre.get('tag', '')) for genre in item.findall('.//Genre'))[:50],
                    'poster': str(poster_url or ""),
                    'fanart': str(main_backdrop_url or backdrop_url or ""),
                    'banner': str(backdrop_url or ""),
                    'flag': 1,
                    'added_at': added_at
                }

        except Exception as err:
            _LOGGER.error("Error processing item %s: %s", item.get('title', 'Unknown'), err)
            return None

    async def async_update(self):
        """Update sensor data."""
        try:
            recently_added = []
            card_json = []
            show_episodes = {}
            self._current_item_ids = set()
            for section_id in self._sections:
                try:
                    data = await self._fetch_recently_added(section_id)
                    if data is not None:
                        for item in data.findall(".//Video"):
                            processed_item = await self._process_item(item)
                            if processed_item:
                                if processed_item.get('number', '').startswith('S'):
                                    show_title = ('plex', processed_item['plex_id']) if 'plex_id' in processed_item else ('title', processed_item['title'])
                                    if show_title not in show_episodes:
                                        show_episodes[show_title] = {
                                            **processed_item,
                                            'episodes': [processed_item['number']],
                                            'added_at': processed_item['added_at']
                                        }
                                    else:
                                        show_episodes[show_title]['episodes'].append(processed_item['number'])
                                        if int(processed_item['added_at']) > int(show_episodes[show_title]['added_at']):
                                            show_episodes[show_title]['added_at'] = processed_item['added_at']
                                            show_episodes[show_title]['episode'] = processed_item['episode']
                                            show_episodes[show_title]['number'] = processed_item['number']
                                else:
                                    recently_added.append(processed_item)

                except Exception as section_err:
                    _LOGGER.error("Error updating section %s: %s", section_id, section_err)

            # Process grouped shows
            for show_data in show_episodes.values():
                episode_count = len(show_data['episodes'])
                if episode_count > 1:
                    show_data['episode'] = f"{episode_count} new episodes ({show_data['number']})"
                del show_data['episodes']
                recently_added.append(show_data)

            # Sort by added date
            recently_added.sort(key=lambda x: int(x.get('added_at', 0)), reverse=True)
            card_json.extend(recently_added[:self._max_items])

            if not card_json:
                card_json.append({
                    'title_default': '$title',
                    'line1_default': '$episode',
                    'line2_default': '$release',
                    'line3_default': '$number - $rating - $runtime',
                    'line4_default': '$genres',
                    'icon': 'mdi:eye-off'
                })

            self._state = len(recently_added)
            self._attributes = {'data': card_json}
            self._available = True
            await self._clean_unused_images(self._current_item_ids)
        except Exception as err:
            _LOGGER.error("Error updating Plex sensor: %s", err)
            self._state = 0
            self._attributes = {'data': []}
            self._available = False

    @classmethod
    async def create_sensors(cls, hass, config):
        """Create a single Plex sensor for all sections."""
        try:
            resolved_connection = _resolve_connection_config(hass, config)
            if not resolved_connection:
                raise Exception("No valid Plex connection found (HA Plex entry or manual URL/token)")

            raw_base_url = str(resolved_connection["url"]).strip()
            base_url = _normalize_base_url(raw_base_url)
            token = resolved_connection["token"]
            verify_ssl = bool(resolved_connection.get("verify_ssl", True))
            if raw_base_url and "://" not in raw_base_url:
                _LOGGER.warning(
                    "Plex URL missing scheme, assuming http://%s",
                    raw_base_url,
                )

            xml_content = None
            selected_base_url = None
            selected_verify_ssl = verify_ssl
            last_error = None

            async with aiohttp.ClientSession() as session:
                route_client = PlexRouteClient(session, token, resolved_connection)
                try:
                    xml_content, selected_route = await route_client.fetch(
                        "/library/sections", accept="application/xml", kind="text"
                    )
                    selected_base_url = selected_route["url"]
                    selected_verify_ssl = selected_route["verify_ssl"]
                except Exception as err:
                    last_error = err

            if not xml_content or not selected_base_url:
                if last_error:
                    raise last_error
                raise Exception("Unable to load Plex sections")

            # Parse XML
            root = ET.fromstring(xml_content)
            sections = [directory.get("key") for directory in root.findall(".//Directory") 
                    if directory.get("key")]

            effective_config = dict(config)
            effective_config[CONF_URL] = selected_base_url
            effective_config[CONF_TOKEN] = token
            effective_config["verify_ssl"] = selected_verify_ssl
            effective_config["connections"] = resolved_connection.get("connections", [])
            effective_config["server_identity"] = resolved_connection.get("server_identity", "")

            # Pass hass as the first argument
            return [cls(hass, async_get_clientsession(hass), effective_config, sections)]

        except Exception as error:
            _LOGGER.error("Error initializing Plex sensors: %s", error)
            return []

async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Set up the Plex sensor."""
    sensors = await PlexMediarrSensor.create_sensors(hass, config)
    async_add_entities(sensors, True)
