import re
from tornado.testing import AsyncHTTPTestCase
from isolated_server import isolated_server


def setUpModule():
    global dashboard
    dashboard = isolated_server()


class HelpTest(AsyncHTTPTestCase):
    def get_app(self):
        dashboard.PORT = self.get_http_port()
        return dashboard.application()

    def test_reader(self):
        self.assertIn(b'id="helpLink"', self.fetch('/').body)
        page = self.fetch('/help')
        self.assertEqual(page.code, 200)
        self.assertIn("frame-ancestors 'none'", page.headers['Content-Security-Policy'])
        html = page.body.decode()
        self.assertNotIn('<script>', html)
        self.assertIn('src="/help/reader.js"', html)
        ids = set(re.findall(r'id="([^"]+)"', html))
        self.assertFalse(set(re.findall(r'href="#([^"]+)"', html)) - ids)
        self.assertEqual(len(re.findall('<article id="fig', html)), 55)
        self.assertEqual(len(re.findall('<h2 id="p', html)), 12)
        self.assertIn('download', html)
        self.assertEqual(self.fetch('/help/reader.js').code, 200)
        for i in range(1, 56):
            src = '/help/%02d.png' % i
            self.assertIn('src="'+src+'"', html)
            image = self.fetch(src)
            self.assertEqual(image.headers['Content-Type'], 'image/png')
            self.assertTrue(image.body.startswith(b'\x89PNG'))

    def test_download_and_scope(self):
        pdf = self.fetch('/help/manual.pdf')
        self.assertEqual(pdf.headers['Content-Type'], 'application/pdf')
        self.assertIn('attachment', pdf.headers['Content-Disposition'])
        self.assertTrue(pdf.body.startswith(b'%PDF-'))
        for url in ['/help/56.png', '/help/00.png', '/help/notes', '/help/readerXjs']:
            self.assertEqual(self.fetch(url).code, 404)
