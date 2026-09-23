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
        """Fetch tweet media information using the FxTwitter status API."""
        api_url = f"https://api.fxtwitter.com/status/{tweet_id}"
        
        try:
            logger.debug("Fetching tweet media tweet_id=%s", tweet_id)
            response = await self.client.get(api_url)
            response.raise_for_status()
            
            data = response.json()
            if data.get("code") in (401, 404):
                logger.info("Tweet not found or private tweet_id=%s", tweet_id)
                raise TwitterAPIError("Tweet not found or is private.")
            if data.get("code") != 200:
                raise TwitterAPIError(
                    f"API Error: {data.get('message') or 'unexpected response'}"
                )

            tweet = data.get("tweet") or {}
            media = self._normalize_media(tweet.get("media") or {})
            if media:
                logger.debug(
                    "Fetched tweet media tweet_id=%s media_count=%s",
                    tweet_id,
                    len(media),
                )
                return media

            logger.debug("Tweet API response has no media tweet_id=%s", tweet_id)
            return []
            
        except httpx.HTTPStatusError as e:
            # Try to extract error message from og:description if possible
            if e.response.status_code == 404:
                logger.info("Tweet not found or private tweet_id=%s", tweet_id)
                raise TwitterAPIError("Tweet not found or is private.")
            
            raise TwitterAPIError(f"HTTP Error {e.response.status_code}")
        except Exception as e:
            logger.exception("Failed to fetch tweet media tweet_id=%s", tweet_id)
            raise TwitterAPIError(f"Unexpected error: {str(e)}")

    async def close(self):
        await self.client.aclose()
