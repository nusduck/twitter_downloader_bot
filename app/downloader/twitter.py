import httpx
import re
import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)

class TwitterAPIError(Exception):
    pass

class TwitterDownloader:
    def __init__(self):
        self.client = httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": "twitter-downloader-bot/1.0"}
        )
        # Enhanced regex for twitter.com and x.com
        self.url_pattern = re.compile(
            r"(?:https?://)?(?:www\.)?(?:twitter\.com|x\.com)/[^/]+/status/(\d+)(?:\S*)",
            re.IGNORECASE
        )
        self.tag_pattern = re.compile(
            r"(?:https?://)?(?:www\.)?(?:twitter\.com|x\.com)/([^/]{1,15})/",
            re.IGNORECASE
        )

    def extract_tweet_ids(self, text: str) -> List[str]:
        ids = self.url_pattern.findall(text)
        return list(dict.fromkeys(ids))  # Deduplicate

    def extract_tweet_tag(self, text: str) -> Optional[str]:
        match = self.tag_pattern.search(text)
        if match:
            return f"#{match.group(1)}"
        return None

    @staticmethod
    def _normalize_media(media: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Convert FxTwitter media records to the bot's existing media shape."""
        items = media.get("all")
        if not isinstance(items, list):
            items = list(media.get("photos") or []) + list(media.get("videos") or [])

        normalized = []
        for item in items:
            if not isinstance(item, dict) or not item.get("url"):
                continue

            source_type = item.get("type")
            if source_type == "photo":
                item_type = "image"
            elif source_type in ("video", "gif"):
                item_type = source_type
            else:
                continue

            result = {"type": item_type, "url": item["url"]}
            if item.get("id") is not None:
                result["id"] = item["id"]
            if item.get("thumbnail_url"):
                result["thumbnail_url"] = item["thumbnail_url"]

            width = item.get("width")
            height = item.get("height")
            if width is not None or height is not None:
                result["size"] = {"width": width, "height": height}
            normalized.append(result)

        return normalized

    async def get_tweet_media(self, tweet_id: str) -> List[Dict[str, Any]]:
        """Switch once to VxTwitter only for recoverable upstream failures."""
        failures = []
        sources = (
            ('FxTwitter', f'https://api.fxtwitter.com/status/{tweet_id}'),
            ('VxTwitter', f'https://api.vxtwitter.com/Twitter/status/{tweet_id}'),
        )
        for source, url in sources:
            try:
                response = await self.client.get(url)
                status = response.status_code
                if status != 200:
                    if status == 429 or 500 <= status < 600:
                        raise ValueError(f'HTTP {status}')
                    reason = ('Tweet not found or is private.' if status in (401, 403, 404)
                              else f'HTTP {status}')
                    raise TwitterAPIError(f'{source}: {reason}')
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError('invalid response structure')
                code = data.get('code', 200 if source == 'VxTwitter' else None)
                if type(code) is not int:
                    raise ValueError('invalid response code')
                if code != 200:
                    if code == 429 or 500 <= code < 600:
                        raise ValueError(f'API code {code}')
                    raise TwitterAPIError(f'{source}: Tweet not found or is private. (code {code})')
                if data.get('protected') is True:
                    raise TwitterAPIError(f'{source}: Tweet not found or is private.')
                if source == 'FxTwitter':
                    tweet = data.get('tweet')
                    if not isinstance(tweet, dict):
                        raise ValueError('invalid tweet structure')
                    if tweet.get('protected') is True:
                        raise TwitterAPIError(f'{source}: Tweet not found or is private.')
                    media = tweet.get('media')
                    if media is None:
                        return []
                    if not isinstance(media, dict):
                        raise ValueError('invalid media structure')
                    if 'all' in media:
                        items = media['all']
                        if not isinstance(items, list):
                            raise ValueError('invalid media list')
                    else:
                        items = []
                        for key in ('photos', 'videos'):
                            records = media.get(key, [])
                            if not isinstance(records, list):
                                raise ValueError('invalid media list')
                            items.extend(records)
                    if any(not isinstance(item, dict) or not isinstance(item.get('url'), str)
                           or not item['url'] or item.get('type') not in ('photo', 'video', 'gif')
                           for item in items):
                        raise ValueError('invalid media record')
                    return self._normalize_media(media)
                items = data.get('media_extended')
                if not isinstance(items, list):
                    raise ValueError('invalid media_extended structure')
                normalized = []
                for item in items:
                    if not isinstance(item, dict):
                        raise ValueError('invalid media record')
                    if (item.get('type') not in ('image', 'video', 'gif')
                            or not isinstance(item.get('url'), str) or not item['url']):
                        raise ValueError('invalid media record')
                    result = {'type': item['type'], 'url': item['url']}
                    if item.get('id_str') is not None:
                        result['id'] = item['id_str']
                    for key in ('size', 'thumbnail_url'):
                        if item.get(key) is not None:
                            expected = dict if key == 'size' else str
                            if not isinstance(item[key], expected):
                                raise ValueError('invalid media record')
                            result[key] = item[key]
                    normalized.append(result)
                return normalized
            except TwitterAPIError as exc:
                # FxTwitter can report a public tweet as missing (for example,
                # when its upstream filters the tweet). Treat that as a source
                # failure and let VxTwitter make the final determination.
                if source == 'FxTwitter':
                    failures.append(str(exc))
                    logger.warning('Tweet source failed source=%s reason=%s', source, exc)
                    continue
                if failures:
                    raise TwitterAPIError('; '.join(failures + [str(exc)])) from exc
                raise
            except (httpx.TransportError, ValueError, TypeError) as exc:
                # Do not expose upstream payloads, URLs or transport messages.
                reason = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, httpx.TransportError) else type(exc).__name__
                if reason not in ('invalid response structure', 'invalid response code',
                                  'invalid tweet structure', 'invalid media structure',
                                  'invalid media list', 'invalid media_extended structure',
                                  'invalid media record') and not re.fullmatch(r'(HTTP|API code) \d{3}', reason):
                    reason = type(exc).__name__
                failures.append(f'{source}: {reason}')
                logger.warning('Tweet source failed source=%s reason=%s', source, reason)
        raise TwitterAPIError('; '.join(failures))

    async def close(self):
        await self.client.aclose()
