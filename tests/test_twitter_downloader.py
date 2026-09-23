import unittest
from unittest.mock import AsyncMock

import httpx

from app.downloader.twitter import TwitterAPIError, TwitterDownloader


class TwitterDownloaderFxTwitterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.downloader = TwitterDownloader()
        self.mock_get = AsyncMock()
        setattr(self.downloader.client, "get", self.mock_get)

    async def asyncTearDown(self):
        await self.downloader.close()

    async def test_maps_fx_twitter_media_in_original_order(self):
        self.mock_get.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", "https://api.fxtwitter.com/status/123456"),
            json={
                "code": 200,
                "message": "OK",
                "tweet": {
                    "media": {
                        "all": [
                            {
                                "type": "photo",
                                "url": "https://media.example/photo.jpg",
                                "width": 1200,
                                "height": 800,
                            },
                            {
                                "type": "video",
                                "id": "video-1",
                                "url": "https://media.example/video.mp4",
                                "thumbnail_url": "https://media.example/thumb.jpg",
                                "width": 1920,
                                "height": 1080,
                            },
                            {
                                "type": "gif",
                                "id": "gif-1",
                                "url": "https://media.example/animation.mp4",
                                "thumbnail_url": "https://media.example/gif-thumb.jpg",
                                "width": 600,
                                "height": 400,
                            },
                        ]
                    }
                },
            },
        )

        media = await self.downloader.get_tweet_media("123456")

        self.assertEqual(
            media,
            [
                {
                    "type": "image",
                    "url": "https://media.example/photo.jpg",
                    "size": {"width": 1200, "height": 800},
                },
                {
                    "type": "video",
                    "id": "video-1",
                    "url": "https://media.example/video.mp4",
                    "thumbnail_url": "https://media.example/thumb.jpg",
                    "size": {"width": 1920, "height": 1080},
                },
                {
                    "type": "gif",
                    "id": "gif-1",
                    "url": "https://media.example/animation.mp4",
                    "thumbnail_url": "https://media.example/gif-thumb.jpg",
                    "size": {"width": 600, "height": 400},
                },
            ],
        )
        self.mock_get.assert_awaited_once_with(
            "https://api.fxtwitter.com/status/123456"
        )

    async def test_reports_private_or_missing_tweet(self):
        self.mock_get.return_value = httpx.Response(
            404, request=httpx.Request("GET", "https://api.fxtwitter.com/status/123456"), json={"code": 404, "message": "NOT_FOUND"}
        )

        with self.assertRaisesRegex(TwitterAPIError, "not found or is private"):
            await self.downloader.get_tweet_media("123456")


if __name__ == "__main__":
    unittest.main()
