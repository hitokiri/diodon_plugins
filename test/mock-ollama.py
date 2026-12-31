# -*- coding: utf-8 -*-
"""
Mock de Ollama para probar el plugin ollama-translate sin cargar el modelo.

Responde como la API de Ollama (/api/generate, /api/tags) con una
"traducción" sintética instantánea.

Uso:
    python3 mock-ollama.py [puerto]     (default: 11435)

Luego apunta el config del plugin a http://localhost:11435 y prueba.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 11435


class MockOllamaHandler(BaseHTTPRequestHandler):

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/api/tags':
            self._send_json({'models': [{'name': 'mock-model'}]})
        elif self.path == '/api/version':
            self._send_json({'version': '0.0.0-mock'})
        else:
            self._send_json({'error': 'not found'}, 404)

    def do_POST(self):
        if self.path != '/api/generate':
            self._send_json({'error': 'not found'}, 404)
            return
        length = int(self.headers.get('Content-Length', 0))
        try:
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {}
        prompt = payload.get('prompt', '')
        # "traducción" sintética: prefijo + texto al revés por palabra
        words = prompt.split()
        fake = '[MOCK-ES] ' + ' '.join(reversed(words))
        self._send_json({
            'model': payload.get('model', 'mock'),
            'created_at': '2026-01-01T00:00:00Z',
            'response': fake,
            'done': True,
        })

    def log_message(self, fmt, *args):
        sys.stderr.write('[mock-ollama] ' + (fmt % args) + '\n')


if __name__ == '__main__':
    server = HTTPServer(('127.0.0.1', PORT), MockOllamaHandler)
    print('mock ollama en http://localhost:%d (Ctrl+C para salir)' % PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass