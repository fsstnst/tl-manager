"""Serve the standalone TL Task Manager V7 demo on Railway.

This is a frontend prototype only: no authentication, persistence, or Telegram bot API.
"""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os


WEB_ROOT = Path(__file__).resolve().parent / 'public'


class StaticApp(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.split('?', 1)[0] == '/healthz':
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(b'ok\n')
            return
        return super().do_GET()

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'strict-origin-when-cross-origin')
        self.send_header('Cache-Control', 'no-store')
        return super().end_headers()

    def log_message(self, format, *args):
        # No real task/personal data is processed in this frontend-only demo.
        return super().log_message(format, *args)


def main():
    port = int(os.environ.get('PORT', '8080'))
    server = ThreadingHTTPServer(('0.0.0.0', port), partial(StaticApp, directory=str(WEB_ROOT)))
    print(f'TL Manager V7 demo listening on 0.0.0.0:{port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
