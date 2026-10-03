import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from telegram.error import BadRequest, TimedOut
from app.bot import handlers


class GifDeliveryTests(unittest.IsolatedAsyncioTestCase):
    kind = 'gif'
    method = 'reply_animation'

    async def send(self, target, stats, url='https://video.twimg.com/a.mp4', **extra):
        await handlers.reply_media(target, stats, [dict(type=self.kind, url=url, **extra)],
                                   '#tag', 'same', caption_url='https://x.com/u/status/123')

    def client_patch(self, respond):
        real_client = httpx.AsyncClient
        return patch.object(handlers.httpx, 'AsyncClient', side_effect=lambda **kw:
                            real_client(transport=httpx.MockTransport(respond), **kw))

    async def test_url_success_counts_once_without_downloading(self):
        target, stats = AsyncMock(), {}
        with patch.object(handlers.httpx, 'AsyncClient') as factory:
            await self.send(target, stats)
            factory.assert_not_called()
        self.assertEqual(getattr(target, self.method).await_count, 1)
        self.assertEqual(stats['stats']['media_downloaded'], 1)

    async def test_fetch_failure_uploads_preserving_caption_and_count(self):
        target, stats = AsyncMock(), {}
        method = getattr(target, self.method)
        paths = []
        async def sent(**kw):
            file = kw['animation' if self.kind == 'gif' else 'video']
            if isinstance(file, str):
                raise BadRequest('webpage_curl_failed')
            self.assertEqual(file.read(), b'media')
            if self.kind == 'video':
                paths.append(file.name)
            self.assertEqual(kw['caption'], 'https://x.com/u/status/123\n#tag')
        method.side_effect = sent
        with self.client_patch(lambda r: httpx.Response(200, content=b'media')):
            await self.send(target, stats)
        self.assertEqual(method.await_count, 2)
        self.assertEqual(stats['stats']['media_downloaded'], 1)
        for path in paths:
            self.assertFalse(os.path.exists(path))
            self.assertFalse(os.path.exists(os.path.dirname(path)))

    async def test_ambiguous_timeout_and_unknown_badrequest_never_retry(self):
        for exc in (TimedOut(), BadRequest('Chat not found')):
            target, stats = AsyncMock(), {}
            getattr(target, self.method).side_effect = exc
            with patch.object(handlers.httpx, 'AsyncClient') as factory:
                with self.assertRaises(type(exc)):
                    await self.send(target, stats)
                factory.assert_not_called()
            self.assertEqual(getattr(target, self.method).await_count, 1)
            self.assertEqual(stats['stats']['media_downloaded'], 0)

    async def test_download_and_upload_failures_propagate(self):
        for status, second in ((404, None), (200, BadRequest('Invalid media')), (200, TimedOut())):
            target, stats = AsyncMock(), {}
            getattr(target, self.method).side_effect = [BadRequest('webpage_curl_failed'), second]
            with self.client_patch(lambda r: httpx.Response(status, content=b'media')):
                with self.assertRaises((httpx.HTTPStatusError, BadRequest, TimedOut)):
                    await self.send(target, stats)
            self.assertEqual(stats['stats']['media_downloaded'], 0)

    async def test_unsafe_download_urls_rejected_before_request(self):
        for authority in ('evil.example', 'video.twimg.com.evil', '127.0.0.1',
                          'user@video.twimg.com', 'video.twimg.com:80', 'video.twimg.com:bad'):
            for scheme in ('https', 'http'):
                target, stats = AsyncMock(), {}
                getattr(target, self.method).side_effect = BadRequest('webpage_curl_failed')
                requests = []
                with self.client_patch(lambda r: requests.append(r) or httpx.Response(200)):
                    with self.assertRaises(ValueError):
                        await self.send(target, stats, f'{scheme}://{authority}/a')
                self.assertEqual(requests, [])
                self.assertEqual(stats['stats']['media_downloaded'], 0)

    async def test_redirect_is_not_followed(self):
        for status in (300, 301, 302, 304, 307, 308, 399):
            target, stats, requests = AsyncMock(), {}, []
            getattr(target, self.method).side_effect = BadRequest('webpage_curl_failed')
            def respond(request):
                requests.append(request)
                return httpx.Response(status, headers={'Location': 'https://evil.example/a'})
            with self.client_patch(respond) as factory:
                with self.assertRaisesRegex(ValueError, 'redirect'):
                    await self.send(target, stats)
                self.assertFalse(factory.call_args.kwargs['follow_redirects'])
            self.assertEqual(len(requests), 1)

    async def test_header_and_stream_limits(self):
        class Oversized(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(51):
                    yield b'x' * (1024 * 1024)
        for header in ({'Content-Length': str(51 * 1024 * 1024)}, {}, {'Content-Length': '1'}):
            target, stats = AsyncMock(), {}
            getattr(target, self.method).side_effect = BadRequest('webpage_curl_failed')
            with patch.object(handlers.config, 'BOT_API_BASE_URL', None):
                with self.client_patch(lambda r: httpx.Response(200, headers=header, stream=Oversized())):
                    with self.assertRaisesRegex(ValueError, 'limit'):
                        await self.send(target, stats)
            self.assertEqual(stats['stats']['media_downloaded'], 0)


class VideoDeliveryTests(GifDeliveryTests):
    kind = 'video'
    method = 'reply_video'

    async def test_same_id_concurrent_uploads_have_distinct_paths(self):
        paths, ready = [], asyncio.Event()
        async def sent(**kw):
            if isinstance(kw['video'], str):
                raise BadRequest('webpage_curl_failed')
            paths.append(kw['video'].name)
            if len(paths) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 2)
            self.assertEqual(kw['video'].read(), b'media')
        targets = [AsyncMock(), AsyncMock()]
        for target in targets:
            target.reply_video.side_effect = sent
        with self.client_patch(lambda r: httpx.Response(200, content=b'media')):
            await asyncio.gather(*(self.send(target, {}, id='same') for target in targets))
        self.assertEqual(len(set(paths)), 2)
        for path in paths:
            self.assertFalse(os.path.exists(os.path.dirname(path)))

    async def test_thumbnail_badrequest_retries_once_without_thumbnail(self):
        target, stats = AsyncMock(), {}
        target.reply_video.side_effect = [BadRequest('webpage_curl_failed'), BadRequest('Invalid thumbnail'), None]
        with self.client_patch(lambda r: httpx.Response(200, content=b'media')):
            await self.send(target, stats, thumbnail_url='https://pbs.twimg.com/t',
                            size={'width': 1920, 'height': 1080})
        calls = target.reply_video.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertIn('thumbnail', calls[1].kwargs)
        self.assertNotIn('thumbnail', calls[2].kwargs)
        self.assertEqual(calls[2].kwargs['width'], 1920)
        self.assertEqual(calls[2].kwargs['height'], 1080)
        self.assertEqual(stats['stats']['media_downloaded'], 1)

    async def test_failed_video_is_not_processed_with_or_without_status(self):
        for status, failure in ((404, None), (200, BadRequest('upload failed')), (200, TimedOut())):
            for status_available in (True, False):
                target, stats = AsyncMock(), {}
                target.reply_video.side_effect = [BadRequest('webpage_curl_failed'), failure]
                if not status_available:
                    target.reply_text.side_effect = BadRequest('no status')
                with patch.object(handlers.downloader, 'get_tweet_media', AsyncMock(return_value=[
                        {'type': 'video', 'url': 'https://video.twimg.com/a.mp4'}])):
                    with self.client_patch(lambda r: httpx.Response(status, content=b'media')):
                        self.assertEqual(await handlers.process_tweet_text('https://x.com/u/status/123',
                                                                          target, stats), 0)
                self.assertEqual(stats['stats']['media_downloaded'], 0)
                if status_available:
                    target.reply_text.return_value.edit_text.assert_awaited()

    async def test_status_cleanup_failure_does_not_undo_success(self):
        target, stats = AsyncMock(), {}
        target.reply_video.side_effect = [BadRequest('webpage_curl_failed'), None]
        target.reply_text.return_value.delete.side_effect = BadRequest('delete failed')
        target.reply_text.return_value.edit_text.side_effect = BadRequest('edit failed')
        with self.client_patch(lambda r: httpx.Response(200, content=b'media')):
            await self.send(target, stats)
        self.assertEqual(stats['stats']['media_downloaded'], 1)

    async def test_upload_failure_cleans_random_temp_directory(self):
        target, stats, paths = AsyncMock(), {}, []
        async def sent(**kw):
            if isinstance(kw['video'], str):
                raise BadRequest('webpage_curl_failed')
            paths.append(kw['video'].name)
            raise BadRequest('upload failed')
        target.reply_video.side_effect = sent
        with self.client_patch(lambda r: httpx.Response(200, content=b'media')):
            with self.assertRaises(BadRequest):
                await self.send(target, stats)
        self.assertEqual(len(paths), 1)
        self.assertFalse(os.path.exists(os.path.dirname(paths[0])))

    async def test_local_api_header_limit_is_two_gib(self):
        for size, allowed in ((51 * 1024 * 1024, True), (2 * 1024 ** 3 + 1, False)):
            target, stats = AsyncMock(), {}
            target.reply_video.side_effect = [BadRequest('webpage_curl_failed'), None]
            with patch.object(handlers.config, 'BOT_API_BASE_URL', 'http://local-api:8081'):
                with self.client_patch(lambda r: httpx.Response(200, content=b'media',
                        headers={'Content-Length': str(size)})):
                    if allowed:
                        await self.send(target, stats)
                        self.assertEqual(stats['stats']['media_downloaded'], 1)
                    else:
                        with self.assertRaisesRegex(ValueError, 'limit'):
                            await self.send(target, stats)

    async def test_thumbnail_safety_and_limit_failures_omit_thumbnail(self):
        for thumb, response in (('http://127.0.0.1/a', httpx.Response(200)),
                ('https://pbs.twimg.com/t', httpx.Response(302, headers={'Location': 'https://evil.example/t'})),
                ('https://pbs.twimg.com/t', httpx.Response(200, headers={'Content-Length': '300000'}))):
            target, stats, requests = AsyncMock(), {}, []
            target.reply_video.side_effect = [BadRequest('webpage_curl_failed'), None]
            def respond(request):
                requests.append(str(request.url))
                return httpx.Response(200, content=b'media') if len(requests) == 1 else response
            with self.client_patch(respond):
                await self.send(target, stats, thumbnail_url=thumb)
            self.assertNotIn('thumbnail', target.reply_video.call_args.kwargs)
            self.assertEqual(len(requests), 1 if thumb.startswith('http:') else 2)
            self.assertEqual(stats['stats']['media_downloaded'], 1)


if __name__ == '__main__':
    unittest.main()
