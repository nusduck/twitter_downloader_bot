import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from telegram.error import BadRequest

from app.bot import handlers


class PhotoDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, urls, target=None, stats=None):
        target = target or AsyncMock()
        stats = stats if stats is not None else {}
        await handlers.reply_media(
            target, stats, [{'type': 'image', 'url': u} for u in urls],
            '#tag', 'test', caption_url='https://x.com/user/status/123',
        )
        return target, stats

    async def test_existing_original_parameter_is_not_duplicated(self):
        url = 'https://pbs.twimg.com/media/photo.jpg?name=orig'
        target, stats = await self.send([url])
        self.assertEqual(target.reply_media_group.call_args.kwargs['media'][0].media, url)
        self.assertEqual(stats['stats']['media_downloaded'], 1)

    async def test_adds_original_size_when_format_parameter_exists(self):
        target, _ = await self.send(['https://pbs.twimg.com/media/photo?format=jpg'])
        url = target.reply_media_group.call_args.kwargs['media'][0].media
        self.assertEqual(parse_qs(urlsplit(url).query), {'format': ['jpg'], 'name': ['orig']})

    async def test_normalizes_duplicate_size_parameters(self):
        target, _ = await self.send(['https://pbs.twimg.com/media/photo.jpg?name=small&name=orig'])
        url = target.reply_media_group.call_args.kwargs['media'][0].media
        self.assertEqual(parse_qs(urlsplit(url).query), {'name': ['orig']})

    async def test_downloads_and_uploads_album_when_telegram_cannot_fetch_url(self):
        target = AsyncMock()
        target.reply_media_group.side_effect = [BadRequest('webpage_curl_failed'), None]
        downloaded = []
        def respond(request):
            downloaded.append(str(request.url))
            return httpx.Response(200, content=b'photo-data', headers={'Content-Type': 'image/jpeg'})
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(handlers.httpx, 'AsyncClient', return_value=client):
            _, stats = await self.send(['https://pbs.twimg.com/media/1.jpg?name=orig',
                                        'https://pbs.twimg.com/media/2.jpg'], target)
        self.assertEqual(target.reply_media_group.await_count, 2)
        self.assertEqual(len(downloaded), 2)
        album = target.reply_media_group.call_args.kwargs['media']
        self.assertEqual(album[0].media.input_file_content, b'photo-data')
        self.assertEqual(album[1].media.input_file_content, b'photo-data')
        self.assertEqual(album[0].caption, 'https://x.com/user/status/123\n#tag')
        self.assertEqual(album[1].caption, '')
        self.assertEqual(stats['stats']['media_downloaded'], 2)

    async def test_does_not_retry_unrelated_bad_request(self):
        target = AsyncMock()
        target.reply_media_group.side_effect = BadRequest('Chat not found')
        with self.assertRaisesRegex(BadRequest, 'Chat not found'):
            await self.send(['https://pbs.twimg.com/media/photo.jpg'], target)
        self.assertEqual(target.reply_media_group.await_count, 1)

    async def test_download_failure_is_propagated_without_incrementing_stats(self):
        target = AsyncMock()
        target.reply_media_group.side_effect = BadRequest('Failed to get HTTP URL content')
        stats = {}
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
        with patch.object(handlers.httpx, 'AsyncClient', return_value=client):
            with self.assertRaises(httpx.HTTPStatusError):
                await self.send(['https://pbs.twimg.com/media/photo.jpg'], target, stats)
        self.assertEqual(stats['stats']['media_downloaded'], 0)
        self.assertEqual(target.reply_media_group.await_count, 1)

    async def test_failed_upload_does_not_increment_stats(self):
        target = AsyncMock()
        target.reply_media_group.side_effect = [BadRequest('webpage_curl_failed'), BadRequest('Invalid photo')]
        stats = {}
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b'photo')))
        with patch.object(handlers.httpx, 'AsyncClient', return_value=client):
            with self.assertRaisesRegex(BadRequest, 'Invalid photo'):
                await self.send(['https://pbs.twimg.com/media/photo.jpg'], target, stats)
        self.assertEqual(stats['stats']['media_downloaded'], 0)

    async def test_rejects_oversized_photo_download(self):
        target = AsyncMock()
        target.reply_media_group.side_effect = BadRequest('webpage_curl_failed')
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=b'x', headers={'Content-Length': str(11 * 1024 * 1024)})
        ))
        with patch.object(handlers.httpx, 'AsyncClient', return_value=client):
            with self.assertRaisesRegex(ValueError, '10 MB'):
                await self.send(['https://pbs.twimg.com/media/photo.jpg'], target)

    async def assert_local_download_rejects_url(self, url):
        target = AsyncMock()
        target.reply_media_group.side_effect = [BadRequest('webpage_curl_failed'), None]
        stats = {}
        requested = []
        def respond(request):
            requested.append(str(request.url))
            return httpx.Response(200, content=b'photo')
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(handlers.httpx, 'AsyncClient', return_value=client):
            with self.assertRaisesRegex(ValueError, 'Unsafe photo URL'):
                await self.send([url], target, stats)
        self.assertEqual(requested, [])
        self.assertEqual(target.reply_media_group.await_count, 1)
        self.assertEqual(stats['stats']['media_downloaded'], 0)

    async def test_rejects_non_https_local_photo_urls(self):
        for url in ('http://pbs.twimg.com/media/photo.jpg',
                    'ftp://pbs.twimg.com/media/photo.jpg',
                    '//pbs.twimg.com/media/photo.jpg'):
            with self.subTest(url=url):
                await self.assert_local_download_rejects_url(url)

    async def test_rejects_non_cdn_and_internal_ip_local_photo_urls(self):
        for host in ('evil.example', 'pbs.twimg.com.evil.example',
                     'evil.pbs.twimg.com', 'pbs.twimg.com.', 'localhost',
                     '127.0.0.1', '10.0.0.1', '192.168.1.1',
                     '169.254.169.254', '[::1]', '[fd00::1]'):
            with self.subTest(host=host):
                await self.assert_local_download_rejects_url(
                    f'https://{host}/media/photo.jpg')

    async def test_rejects_userinfo_and_non_default_port_local_photo_urls(self):
        for authority in ('user@pbs.twimg.com', 'user:pass@pbs.twimg.com',
                          '@pbs.twimg.com', 'pbs.twimg.com:80',
                          'pbs.twimg.com:8443'):
            with self.subTest(authority=authority):
                await self.assert_local_download_rejects_url(
                    f'https://{authority}/media/photo.jpg')

    async def test_rejects_photo_redirects_without_following_them(self):
        real_client = httpx.AsyncClient
        for status in (300, 301, 302, 303, 304, 305, 307, 308, 399):
            for destination in ('https://pbs.twimg.com/media/other.jpg',
                                'http://169.254.169.254/latest/meta-data/'):
                with self.subTest(status=status, destination=destination):
                    requested = []
                    def respond(request):
                        requested.append(str(request.url))
                        if len(requested) == 1:
                            return httpx.Response(status, headers={'Location': destination})
                        return httpx.Response(200, content=b'photo')
                    def make_client(**kwargs):
                        return real_client(transport=httpx.MockTransport(respond), **kwargs)
                    target = AsyncMock()
                    target.reply_media_group.side_effect = [BadRequest('webpage_curl_failed'), None]
                    stats = {}
                    with patch.object(handlers.httpx, 'AsyncClient', side_effect=make_client) as factory:
                        with self.assertRaises(Exception) as raised:
                            await self.send(['https://pbs.twimg.com/media/photo.jpg'], target, stats)
                    self.assertIsInstance(raised.exception, ValueError)
                    self.assertRegex(str(raised.exception), 'Photo redirects are not allowed')
                    self.assertIs(factory.call_args.kwargs['follow_redirects'], False)
                    self.assertEqual(requested, ['https://pbs.twimg.com/media/photo.jpg?name=orig'])
                    self.assertEqual(target.reply_media_group.await_count, 1)
                    self.assertEqual(stats['stats']['media_downloaded'], 0)

    async def test_rejects_streamed_photo_over_limit_without_trusting_content_length(self):
        class OversizedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'x' * (10 * 1024 * 1024)
                yield b'x'
        for headers in ({}, {'Content-Length': '1'}):
            with self.subTest(headers=headers):
                target = AsyncMock()
                target.reply_media_group.side_effect = BadRequest('webpage_curl_failed')
                stats = {}
                client = httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, stream=OversizedStream(), headers=headers)
                ))
                with patch.object(handlers.httpx, 'AsyncClient', return_value=client):
                    with self.assertRaisesRegex(ValueError, '10 MB'):
                        await self.send(['https://pbs.twimg.com/media/photo.jpg'], target, stats)
                self.assertEqual(target.reply_media_group.await_count, 1)
                self.assertEqual(stats['stats']['media_downloaded'], 0)


if __name__ == '__main__':
    unittest.main()
