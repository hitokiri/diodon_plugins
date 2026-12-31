# -*- coding: utf-8 -*-
"""
Ollama Translate — plugin para Diodon.

Traduce el texto copiado al portapapeles usando un servidor Ollama local.

Modos de uso:
  - Automático: cada item de texto nuevo que llega al portapapeles se
    traduce y se agrega al historial de Diodon (configurable).
  - Manual:    `diodon translate`          -> traduce el item actual
               `diodon translate hola mundo` -> traduce el texto dado

Configuración: ~/.config/diodon/ollama-translate.json (se crea sola)
Logs:          ~/.local/state/diodon/ollama-translate.log
"""

import gi

gi.require_version('Diodon', '1.0')
gi.require_version('Peas', '1.0')
from gi.repository import GObject, Peas, Diodon, GLib, Gio  # noqa: E402

import json
import os
import threading
import time
import urllib.error
import urllib.request

CONFIG_DIR = os.path.join(
    os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')),
    'diodon')
CONFIG_PATH = os.path.join(CONFIG_DIR, 'ollama-translate.json')

STATE_DIR = os.path.join(
    os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
    'diodon')
LOG_PATH = os.path.join(STATE_DIR, 'ollama-translate.log')

ORIGIN_MARKER = 'ollama-translate'

DEFAULT_CONFIG = {
    'enabled': True,
    'auto_translate': True,
    'model': 'gemma3:12b-it-qat',
    'target_language': 'es',
    'ollama_url': 'http://localhost:11434',
    'min_length': 3,
    'max_length': 5000,
    'timeout': 120,
    'temperature': 0.2,
    'clipboard_types': ['CLIPBOARD'],
    'dedup_seconds': 90,
    'verbose': False,
}

SYSTEM_PROMPT = (
    'You are a professional translation engine.\n'
    'Translate the user text to {lang}.\n'
    'Rules:\n'
    '- Detect the source language automatically.\n'
    '- Reply with ONLY the translation: no explanations, no notes, '
    'no quotes around the text.\n'
    '- Preserve formatting, line breaks, lists and placeholders.\n'
    '- Do not translate code, shell commands or file paths.\n'
    '- If the text is already in {lang}, reply with it unchanged.'
)


def log(msg, debug=False, config=None):
    """Escribe en el log del plugin. Los mensajes debug solo si verbose."""
    if debug and not (config or {}).get('verbose', False):
        return
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write('[%s] %s\n' % (stamp, msg))
    except OSError:
        pass


def load_config():
    """Carga la configuración; si no existe, la crea con valores por defecto."""
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            user_cfg = json.load(f)
        if isinstance(user_cfg, dict):
            cfg.update(user_cfg)
    except FileNotFoundError:
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
                json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
                f.write('\n')
            log('config file created at %s' % CONFIG_PATH)
        except OSError as e:
            log('could not create config file: %s' % e)
    except (json.JSONDecodeError, OSError) as e:
        log('config error (%s); using defaults' % e)
    return cfg


class OllamaTranslatePlugin(GObject.Object, Peas.Activatable):
    """Plugin de Diodon que traduce items del portapapeles con Ollama."""

    __gtype_name__ = 'OllamaTranslatePlugin'

    object = GObject.Property(type=GObject.Object)

    # ------------------------------------------------------------------
    # Ciclo de vida del plugin (interfaz Peas.Activatable)
    # ------------------------------------------------------------------

    def do_activate(self):
        self.config = load_config()
        self.controller = self.object
        self._recent = {}
        self._config_monitor = None

        self._add_item_id = self.controller.connect(
            'on-add-item', self._on_add_item)

        self._app_action = None
        self._register_app_action()

        self._watch_config()
        log('activated (auto_translate=%s, model=%s -> %s)' % (
            self.config.get('auto_translate'),
            self.config.get('model'),
            self.config.get('target_language')))

    def do_deactivate(self):
        try:
            if getattr(self, '_add_item_id', None):
                self.controller.disconnect(self._add_item_id)
            if getattr(self, '_app_action', None) is not None:
                app = Gio.Application.get_default()
                if app is not None:
                    app.remove_action('translate')
            if self._config_monitor is not None:
                self._config_monitor.cancel()
            log('deactivated')
        except Exception as e:
            log('deactivate error: %s' % e)

    def do_update_state(self):
        pass

    # ------------------------------------------------------------------
    # Configuración
    # ------------------------------------------------------------------

    def _watch_config(self):
        try:
            gfile = Gio.File.new_for_path(CONFIG_PATH)
            self._config_monitor = gfile.monitor_file(
                Gio.FileMonitorFlags.NONE, None)
            self._config_monitor.connect('changed', self._on_config_changed)
        except GLib.Error as e:
            log('cannot watch config file: %s' % e)

    def _on_config_changed(self, *args):
        self.config = load_config()
        log('config reloaded')

    # ------------------------------------------------------------------
    # Traducción automática
    # ------------------------------------------------------------------

    def _on_add_item(self, controller, item):
        try:
            if not self.config.get('enabled', True):
                return
            if not self.config.get('auto_translate', True):
                return

            # No traducir nuestras propias traducciones (anti-loop)
            if item.get_origin() == ORIGIN_MARKER:
                return

            type_name = item.get_clipboard_type().value_nick.upper()
            allowed = [t.upper() for t in
                       self.config.get('clipboard_types', ['CLIPBOARD'])]
            if type_name not in allowed:
                return

            text = item.get_text()
            if not text:
                return
            text = text.strip()
            if len(text) < self.config.get('min_length', 3):
                return
            if len(text) > self.config.get('max_length', 5000):
                return

            # Dedup: no re-traducir texto recién traducido
            now = time.time()
            ttl = self.config.get('dedup_seconds', 90)
            self._recent = {k: v for k, v in self._recent.items()
                            if now - v < ttl}
            if text in self._recent:
                return
            self._recent[text] = now

            log('copy detected (%d chars, %s): %r' % (
                len(text), type_name, text[:80]),
                debug=True, config=self.config)
            self._translate(text)
        except Exception as e:
            log('on-add-item error: %s' % e)

    # ------------------------------------------------------------------
    # Worker de traducción (thread + Ollama HTTP API)
    # ------------------------------------------------------------------

    def _translate(self, text):
        t = threading.Thread(target=self._worker, args=(text,), daemon=True)
        t.start()

    def _worker(self, text):
        try:
            translation = self._call_ollama(text)
        except urllib.error.URLError as e:
            log('ollama unreachable (%s): %s' % (
                self.config.get('ollama_url'), e))
            return
        except Exception as e:
            log('ollama error: %s' % e)
            return

        if not translation:
            log('empty translation response')
            return
        if translation == text:
            log('text already in target language; nothing to add',
                debug=True, config=self.config)
            return

        log('translation ready (%d chars): %r' % (
            len(translation), translation[:80]),
            debug=True, config=self.config)
        GLib.idle_add(self._add_translation, translation)

    def _call_ollama(self, text):
        url = self.config['ollama_url'].rstrip('/') + '/api/generate'
        payload = {
            'model': self.config['model'],
            'system': SYSTEM_PROMPT.format(
                lang=self.config['target_language']),
            'prompt': text,
            'stream': False,
            'options': {
                'temperature': self.config.get('temperature', 0.2),
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(
                req, timeout=self.config.get('timeout', 120)) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return (data.get('response') or '').strip()

    def _add_translation(self, translation):
        """Agrega la traducción al historial (se ejecuta en main thread)."""
        try:
            def _done(source, res):
                try:
                    self.controller.add_text_item_finish(res)
                    log('translation added to history')
                except Exception as e:
                    log('add_text_item_finish error: %s' % e)
                return False

            self.controller.add_text_item(
                Diodon.ClipboardType.CLIPBOARD,
                translation,
                ORIGIN_MARKER,
                _done)
        except Exception as e:
            log('add_translation error: %s' % e)

    # ------------------------------------------------------------------
    # Traducción manual:  diodon translate [texto...]
    #
    # Nota: NO se usa Controller.add_command_line_action() a propósito:
    # su ActionCallback es un delegate de Vala que PyGObject no sabe
    # marshaliar (crashea el intérprete embebido con
    # _arg_cache_new_for_interface). En su lugar se registra el mismo
    # Gio.SimpleAction directamente en la GApplication por defecto, que
    # es exactamente lo que add_command_line_action() hace por dentro;
    # main.vala despacha `diodon translate ...` a cualquier acción
    # registrada en la aplicación.
    # ------------------------------------------------------------------

    def _register_app_action(self):
        try:
            app = Gio.Application.get_default()
            if app is None:
                log('no default GApplication; manual command unavailable')
                return
            action = Gio.SimpleAction.new(
                'translate', GLib.VariantType.new('as'))
            action.connect('activate', self._on_translate_activated)
            app.add_action(action)
            self._app_action = action
            try:
                descs = self.controller.get_command_descriptions()
                descs['translate'] = (
                    'Translate the current clipboard item '
                    '(or given text) with Ollama')
            except Exception as e:
                log('could not add command description: %s' % e)
            log("command registered: 'diodon translate [text...]'")
        except Exception as e:
            log('could not register app action: %s' % e)

    def _on_translate_activated(self, action, parameter):
        args = []
        try:
            if parameter is not None:
                unpacked = parameter.unpack()
                if isinstance(unpacked, (list, tuple)):
                    args = [str(p) for p in unpacked]
                elif unpacked is not None:
                    args = [str(unpacked)]
        except Exception as e:
            log('bad action parameter: %s' % e)
        self._handle_translate(args)

    def _handle_translate(self, args):
        try:
            log('translate command: %r' % args)
            if args:
                text = ' '.join(args).strip()
            else:
                item = self.controller.get_current_item(
                    Diodon.ClipboardType.CLIPBOARD)
                if item is None:
                    log('no current clipboard item to translate')
                    return
                text = (item.get_text() or '').strip()

            if not text:
                log('nothing to translate')
                return
            self._translate(text)
        except Exception as e:
            log('translate command error: %s' % e)