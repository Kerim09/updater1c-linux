"""Offline checks with real requests redirect handling and a fake HTTP transport."""

import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from core.onec_download_client import OneCDownloadSession
from core.onec_releases_client import OneCReleasesClient


class DownloadBoundaries(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.reply = lambda url: (200, "", {})
        transport = patch.object(requests.adapters.HTTPAdapter, "send", autospec=True,
                                 side_effect=self.respond)
        transport.start()
        self.addCleanup(transport.stop)
        self.releases = OneCReleasesClient("fixture", "fixture")
        self.releases._authenticated = True
        self.downloads = OneCDownloadSession("fixture", "fixture")
        for client in (self.releases, self.downloads):
            client.session.trust_env = False
            self.addCleanup(client.session.close)

    def respond(self, adapter, request, **kwargs):
        self.sent.append(request)
        status, body, headers = self.reply(request.url)
        response = requests.Response()
        response.request = request
        response.status_code = status
        response.url = request.url
        response.headers.update(headers)
        response.encoding = "utf-8"
        response._content = body.encode()
        response._content_consumed = True
        return response

    def test_external_catalog_links_cannot_receive_basic_auth(self):
        for url in ("//other.invalid/version_file", "http://releases.1c.ru/version_file"):
            with self.subTest(url=url):
                self.sent.clear()
                try:
                    self.releases.get(url)
                except (RuntimeError, ValueError):
                    pass
                self.assertFalse(any("Authorization" in r.headers for r in self.sent))
                self.assertFalse(any(r.url.startswith("http:") for r in self.sent))

    def test_ticket_post_is_never_replayed_to_another_site(self):
        def redirect(url):
            if urlsplit(url).hostname == "login.1c.ru":
                return 307, "", {"Location": "https://other.invalid/example"}
            return 200, "{}", {}

        self.reply = redirect
        with self.assertRaises((RuntimeError, ValueError)):
            self.releases._get_ticket("releases.1c.ru")
        self.assertEqual([urlsplit(r.url).hostname for r in self.sent], ["login.1c.ru"])

    def test_catalog_redirect_never_downgrades_to_http(self):
        self.reply = lambda url: (
            (302, "", {"Location": "http://releases.1c.ru/example"})
            if url.startswith("https:") else (200, "ok", {})
        )
        with self.assertRaises((RuntimeError, ValueError)):
            self.releases.get("/version_files")
        self.assertEqual(len(self.sent), 1)

    def test_errors_omit_query_and_response_body(self):
        self.reply = lambda url: (403, "BODY_MARKER", {})
        with self.assertRaises(RuntimeError) as error:
            self.releases.get("/version_file?signature=QUERY_MARKER")
        self.assertIn("403", str(error.exception))
        self.assertNotIn("MARKER", str(error.exception))
        with self.assertRaises(RuntimeError) as error:
            self.releases._get_ticket("releases.1c.ru")
        self.assertNotIn("MARKER", str(error.exception))

    def test_rejected_redirect_omits_both_file_urls(self):
        self.reply = lambda url: (302, "", {"Location": "http://cdn.invalid/SECOND_MARKER"})
        with self.assertRaises(RuntimeError) as error:
            self.downloads.get("https://dl03.1c.ru/public/file/get/FIRST_MARKER")
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("MARKER", str(error.exception))

    def test_file_url_rejects_embedded_userinfo(self):
        with self.assertRaises((RuntimeError, ValueError)):
            self.downloads.get("https://fixture@dl03.1c.ru/public/file/get/example")
        self.assertFalse(self.sent)

    def test_versions_follow_product_links_not_surrounding_page_text(self):
        def page(url):
            project = """
                <a href="/version_files?nick=Platform83&amp;ver=8.3.27.9">9</a>
                <a href="/version_files?nick=Platform83&amp;ver=8.3.27.11">11</a>
                <a href="https://other.invalid/version_files?nick=Platform83&ver=8.3.27.99">x</a>
                <a href="/version_files?nick=Demo&ver=8.5.1.777">Демо</a>
            """
            total = """
                Требования к платформе 8.3.10.1
                <a href="/version_files?nick=AnotherProject&ver=8.3.27.123">Другой продукт</a>
            """
            return 200, total if urlsplit(url).path == "/total" else project, {}

        self.reply = page
        self.assertEqual(self.releases.platform_versions(), ["8.3.27.11", "8.3.27.9"])

    def test_file_list_rejects_navigation_and_other_releases(self):
        self.reply = lambda url: (200, """
            <a href="/version_files?nick=Platform83&ver=8.3.27.11">Назад</a>
            <a href="/version_file?nick=Demo&ver=8.3.27.11&path=demo.zip">Демо</a>
            <a href="/version_file?nick=Platform83&ver=8.3.27.9&path=old.zip">Архив</a>
            <a href="//other.invalid/version_file?nick=Platform83&ver=8.3.27.11&path=foreign.zip">x</a>
            <a href="/version_file?nick=Platform83&amp;ver=8.3.27.11&amp;path=dir%5CLinux.zip">Linux</a>
        """, {})
        files = self.releases.version_files("8.3.27.11")
        self.assertEqual([f["fileName"] for f in files], ["Linux.zip"])
        self.assertEqual(files[0]["versionFileUrl"],
                         "https://releases.1c.ru/version_file?nick=Platform83&ver=8.3.27.11&path=dir%5CLinux.zip")
