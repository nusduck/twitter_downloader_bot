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
        self.assertEqual(self.mock_get.await_count, 2)


class SourceFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def run_source(self, first, second=None):
        downloader = TwitterDownloader()
        urls = []
        def respond(request):
            urls.append(str(request.url))
            value = first if len(urls) == 1 else second
            if isinstance(value, Exception):
                raise value
            status, payload = value
            return httpx.Response(status, json=payload)
        await downloader.client.aclose()
        downloader.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            return await downloader.get_tweet_media('123'), urls
        finally:
            self.urls = urls
            await downloader.close()

    async def test_recoverable_failures_use_vx_and_normalize_all_types(self):
        vx = {'id_str': '123', 'media_extended': [
            {'type': kind, 'url': 'https://video.twimg.com/a', 'id_str': kind,
             'size': {'width': 12, 'height': 34}, 'thumbnail_url': 'https://pbs.twimg.com/t'}
            for kind in ('image', 'video', 'gif')]}
        for first in ((503, {}), (429, {}), (200, {'code': 503}),
                      (200, []), (200, {'code': 200, 'tweet': []}),
                      (200, {'code': 200, 'tweet': {'media': {'all': [None]}}}),
                      (200, {'code': 200, 'tweet': {'media': {'all': [{'type': 'photo'}]}}}),
                      (200, {'code': 200, 'tweet': {'media': {'photos': 'bad'}}}),
                      httpx.ReadTimeout('timeout'), httpx.ConnectError('offline')):
            with self.subTest(first=first):
                media, urls = await self.run_source(first, (200, vx))
                self.assertEqual(urls, ['https://api.fxtwitter.com/status/123',
                                        'https://api.vxtwitter.com/Twitter/status/123'])
                self.assertEqual(media, [dict(type=k, url='https://video.twimg.com/a', id=k,
                    size={'width': 12, 'height': 34}, thumbnail_url='https://pbs.twimg.com/t')
                    for k in ('image', 'video', 'gif')])

    async def test_falsey_non_list_fx_records_use_backup(self):
        for key in ('photos', 'videos'):
            for value in (False, 0, '', {}, None):
                with self.subTest(key=key, value=value):
                    media, urls = await self.run_source(
                        (200, {'code': 200, 'tweet': {'media': {key: value}}}),
                        (200, {'media_extended': []}),
                    )
                    self.assertEqual(media, [])
                    self.assertEqual(len(urls), 2)

    async def test_non_string_vx_url_reports_both_source_failures(self):
        for url in (123, True, ['https://video.twimg.com/a'], {'url': 'x'}):
            with self.subTest(url=url):
                with self.assertRaisesRegex(TwitterAPIError, r'FxTwitter.*503.*VxTwitter.*invalid media record'):
                    await self.run_source((503, {}), (200, {'media_extended': [
                        {'type': 'video', 'url': url},
                    ]}))
                self.assertEqual(len(self.urls), 2)

    async def test_boolean_fx_code_is_recoverable_structure_error(self):
        for code in (True, False):
            with self.subTest(code=code):
                media, urls = await self.run_source(
                    (200, {'code': code}),
                    (200, {'media_extended': []}),
                )
                self.assertEqual(media, [])
                self.assertEqual(len(urls), 2)

    async def test_invalid_vx_optional_metadata_reports_both_failures(self):
        for fields in ({'size': 'invalid'}, {'size': []}, {'thumbnail_url': 123}):
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(TwitterAPIError, r'FxTwitter.*VxTwitter.*invalid media record'):
                    await self.run_source((503, {}), (200, {'media_extended': [
                        dict(type='video', url='https://video.twimg.com/a', **fields),
                    ]}))

    async def test_fx_missing_or_private_falls_back_to_vx(self):
        vx = {'id_str': '123', 'media_extended': [
            {'type': 'image', 'url': 'https://pbs.twimg.com/media/a.jpg'},
        ]}
        for first in ((404, {}), (401, {}), (403, {}),
                      (200, {'code': 404}), (200, {'code': 401}),
                      (200, {'code': 403})):
            with self.subTest(first=first):
                media, urls = await self.run_source(first, (200, vx))
                self.assertEqual(urls, ['https://api.fxtwitter.com/status/123',
                                        'https://api.vxtwitter.com/Twitter/status/123'])
                self.assertEqual(media, [{'type': 'image', 'url': 'https://pbs.twimg.com/media/a.jpg'}])

    async def test_both_sources_missing_reports_not_found(self):
        with self.assertRaisesRegex(TwitterAPIError, r'FxTwitter.*not found or is private.*VxTwitter.*not found or is private'):
            await self.run_source((404, {}), (404, {}))
        self.assertEqual(len(self.urls), 2)

    async def test_legal_no_media_does_not_fallback(self):
        media, urls = await self.run_source((200, {'code': 200, 'tweet': {'media': None}}))
        self.assertEqual(media, [])
        self.assertEqual(len(urls), 1)

    async def test_both_errors_identify_sources(self):
        with self.assertRaisesRegex(TwitterAPIError, r'FxTwitter.*503.*VxTwitter.*502'):
            await self.run_source((503, {}), (502, {}))
        self.assertEqual(len(self.urls), 2)

    async def test_invalid_json_uses_backup(self):
        downloader = TwitterDownloader()
        await downloader.client.aclose()
        urls = []
        def respond(request):
            urls.append(str(request.url))
            return (httpx.Response(200, text='not JSON') if len(urls) == 1
                    else httpx.Response(200, json={'id_str': '123', 'media_extended': []}))
        downloader.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            self.assertEqual(await downloader.get_tweet_media('123'), [])
            self.assertEqual(len(urls), 2)
        finally:
            await downloader.close()


if __name__ == "__main__":
    unittest.main()
