"""A writable WebDAV view of the existing Immich external-library files."""
from __future__ import annotations

import argparse
import email.utils
import html
import http.server
import mimetypes
from pathlib import Path
import shutil
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape


def server(root, *, bind='172.17.0.1', port=18344):
    root = Path(root).resolve()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def location(self, value):
            path = (root / unquote(urlsplit(value).path).lstrip('/')).resolve()
            if path != root and root not in path.parents:
                raise PermissionError(value)
            return path

        def reply(self, status, body=b'', content_type=None):
            self.send_response(status)
            if content_type:
                self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(200)
            self.send_header('DAV', '1')
            self.send_header('Allow', 'OPTIONS, GET, HEAD, PROPFIND, MKCOL, MOVE, DELETE, PUT')
            self.send_header('Content-Length', '0')
            self.end_headers()

        def entry(self, path):
            stat = path.stat()
            directory = path.is_dir()
            relative = path.relative_to(root).as_posix()
            href = '/' if relative == '.' else '/' + relative
            if directory:
                href = href.rstrip('/') + '/'
            resource = '<d:collection/>' if directory else ''
            kind = 'httpd/unix-directory' if directory else mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
            return ('<d:response><d:href>' + escape(quote(href, safe='/')) + '</d:href>'
                    '<d:propstat><d:prop><d:displayname>' + escape(path.name) + '</d:displayname>'
                    '<d:resourcetype>' + resource + '</d:resourcetype><d:getcontentlength>'
                    + str(0 if directory else stat.st_size) + '</d:getcontentlength><d:getcontenttype>'
                    + kind + '</d:getcontenttype><d:getlastmodified>'
                    + email.utils.formatdate(stat.st_mtime, usegmt=True) + '</d:getlastmodified>'
                    '<d:getetag>"' + str(stat.st_mtime_ns) + '-' + str(stat.st_size) + '"</d:getetag>'
                    '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>')

        def do_PROPFIND(self):
            if int(self.headers.get('Content-Length', '0')):
                self.rfile.read(int(self.headers['Content-Length']))
            path = self.location(self.path)
            if not path.exists():
                self.reply(404); return
            entries = [path]
            if path.is_dir() and self.headers.get('Depth', '1') != '0':
                entries += sorted(path.iterdir())
            body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">'
                    + ''.join(self.entry(item) for item in entries) + '</d:multistatus>').encode()
            self.reply(207, body, 'application/xml; charset=utf-8')

        def do_GET(self):
            path = self.location(self.path)
            if not path.exists():
                self.reply(404); return
            if path.is_dir():
                body = ('<!doctype html><title>School fair NAS</title><h1>' + html.escape(path.name)
                        + '</h1><ul>' + ''.join('<li><a href="' + quote(item.name) + ('/' if item.is_dir() else '')
                           + '">' + html.escape(item.name) + '</a></li>' for item in sorted(path.iterdir())) + '</ul>').encode()
                self.reply(200, body, 'text/html; charset=utf-8'); return
            data = path.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Last-Modified', email.utils.formatdate(path.stat().st_mtime, usegmt=True))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        do_HEAD = do_GET

        def do_MKCOL(self):
            path = self.location(self.path)
            if path.exists():
                self.reply(405); return
            if not path.parent.is_dir():
                self.reply(409); return
            path.mkdir()
            self.reply(201)

        def do_MOVE(self):
            source = self.location(self.path)
            target = self.location(self.headers['Destination'])
            if not source.exists():
                self.reply(404); return
            if not target.parent.is_dir():
                self.reply(409); return
            existed = target.exists()
            if existed and self.headers.get('Overwrite', 'T') == 'F':
                self.reply(412); return
            if existed:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            source.rename(target)
            self.reply(204 if existed else 201)

        def do_DELETE(self):
            path = self.location(self.path)
            if not path.exists():
                self.reply(404); return
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            self.reply(204)

        def do_PUT(self):
            path = self.location(self.path)
            if not path.parent.is_dir():
                self.reply(409); return
            existed = path.exists()
            path.write_bytes(self.rfile.read(int(self.headers['Content-Length'])))
            self.reply(204 if existed else 201)

        def log_message(self, *_):
            pass

    return http.server.ThreadingHTTPServer((bind, int(port)), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--bind', default='172.17.0.1')
    parser.add_argument('--port', type=int, default=18344)
    args = parser.parse_args()
    server(args.root, bind=args.bind, port=args.port).serve_forever()


if __name__ == '__main__':
    main()
