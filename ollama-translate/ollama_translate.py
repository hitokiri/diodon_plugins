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
gi.require_version('Gtk', '3.0')
gi.require_version('Peas', '1.0')
gi.require_version('PeasGtk', '1.0')
from gi.repository import (  # noqa: E402
    GObject, Peas, PeasGtk, Diodon, GLib, Gio, Gtk)

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

# diodon_common vive en la raíz de plugins (install.sh lo copia ahí)
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from diodon_common import register_cli_action, unpack_action_args  # noqa: E402

CONFIG_DIR = os.path.join(
    os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')),
    'diodon')
CONFIG_PATH = os.path.join(CONFIG_DIR, 'ollama-translate.json')

STATE_DIR = os.path.join(
    os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
    'diodon')
LOG_PATH = os.path.join(STATE_DIR, 'ollama-translate.log')

ORIGIN_MARKER = 'ollama-translate'

DEFAULT_POSTPROCESS_PROMPT = (
    'Improve the following translation into {lang}: make it sound '
    'natural and fix context errors or false friends.\n'
    'Return ONLY the improved translation.\n\n'
    '{text}'
)

EDIT_SYSTEM_PROMPT = (
    'You are a translation post-editor.\n'
    'Apply the user instructions to the text and reply with ONLY the '
    'final text: no explanations, no quotes around the text.\n'
)

DEFAULT_CONFIG = {
    'enabled': True,
    'auto_translate': True,
    'model': 'gemma3:12b-it-qat',
    'from_language': '',
    'target_language': 'es',
    'ollama_url': 'http://localhost:11434',
    'min_length': 3,
    'max_length': 5000,
    'timeout': 120,
    'temperature': 0.2,
    'clipboard_types': ['CLIPBOARD'],
    'dedup_seconds': 90,
    'postprocess': False,
    'postprocess_prompt': DEFAULT_POSTPROCESS_PROMPT,
    'verbose': False,
}

SYSTEM_PROMPT = (
    'You are a professional translation engine.\n'
    'Translate the user text from {src} to {lang}.\n'
    'Rules:\n'
    '- If {src} is "auto", detect the source language automatically.\n'
    '- Reply with ONLY the translation: no explanations, no notes, '
    'no quotes around the text.\n'
    '- Preserve formatting, line breaks, lists and placeholders.\n'
    '- Do not translate code, shell commands or file paths.\n'
    '- If the text is already in {lang}, reply with it unchanged.'
)

LANGUAGES = (
    'auto', 'es', 'en', 'fr', 'de', 'it', 'pt', 'ca', 'gl', 'eu',
    'nl', 'pl', 'ru', 'uk', 'ja', 'zh', 'ko', 'ar', 'tr', 'hi',
    'sv', 'da', 'no', 'fi', 'cs', 'hu', 'ro', 'el', 'th', 'vi', 'id',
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


def save_config(cfg):
    """Escribe la config; el FileMonitor la recarga en caliente."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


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


class OllamaTranslatePlugin(
        GObject.Object, Peas.Activatable, PeasGtk.Configurable):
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

    def _generate(self, system, prompt):
        url = self.config['ollama_url'].rstrip('/') + '/api/generate'
        # Endurecimiento: la url viene del config del usuario; restringirla
        # a http/https impide que file:// u otro esquema acceda a archivos
        scheme = urlparse(url).scheme
        if scheme not in ('http', 'https'):
            raise ValueError(
                'ollama_url debe ser http/https (es %r)' % scheme)
        payload = {
            'model': self.config['model'],
            'system': system,
            'prompt': prompt,
            'stream': False,
            'options': {
                'temperature': self.config.get('temperature', 0.2),
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json'})
        # URL endurecida arriba (scheme validado a http/https): el aviso de
        # semgrep por url dinámica es falso positivo en este modelo de amenaza
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(
                req, timeout=self.config.get('timeout', 120)) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return (data.get('response') or '').strip()

    def _call_ollama(self, text):
        lang = self.config['target_language']
        src = self.config.get('from_language') or 'auto'
        translation = self._generate(
            SYSTEM_PROMPT.format(src=src, lang=lang), text)
        if self.config.get('postprocess') and translation:
            try:
                template = self.config.get(
                    'postprocess_prompt', DEFAULT_POSTPROCESS_PROMPT)
                improved = self._generate(
                    EDIT_SYSTEM_PROMPT,
                    template.replace('{lang}', lang)
                            .replace('{text}', translation))
                if improved:
                    translation = improved
            except Exception as e:
                log('postprocess failed (keeping raw translation): %s' % e)
        return translation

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
        self._app_action = register_cli_action(
            self.controller, 'translate', self._on_translate_activated,
            'Translate the current clipboard item (or given text) with '
            'Ollama', log)

    def _on_translate_activated(self, action, parameter):
        self._handle_translate(unpack_action_args(parameter))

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

    # ------------------------------------------------------------------
    # UI de configuración: Preferences -> Plugins -> Ollama Translate ->
    # Preferences (PeasGtk.Configurable)
    # ------------------------------------------------------------------

    def do_create_configure_widget(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(12)

        grid = Gtk.Grid(column_spacing=16, row_spacing=6)
        self._chk_enabled = Gtk.CheckButton(label='Activar plugin')
        self._chk_auto = Gtk.CheckButton(label='Traducir automático')
        self._chk_verbose = Gtk.CheckButton(label='Log detallado')
        self._chk_post = Gtk.CheckButton(label='Post-proceso')
        grid.attach(self._chk_enabled, 0, 0, 1, 1)
        grid.attach(self._chk_auto, 1, 0, 1, 1)
        grid.attach(self._chk_verbose, 2, 0, 1, 1)
        grid.attach(self._chk_post, 3, 0, 1, 1)

        self._entries = {}
        row = 1
        grid.attach(Gtk.Label(label='URL de Ollama:'), 0, row, 1, 1)
        entry = Gtk.Entry()
        entry.set_hexpand(True)
        entry.connect(
            'changed',
            lambda e: self._cfg_changed('ollama_url', e.get_text()))
        self._entries['ollama_url'] = entry
        grid.attach(entry, 1, row, 2, 1)
        row += 1

        self._lang_combos = {}
        for key, label_text, langs in (
                ('from_language', 'Desde', LANGUAGES),
                ('target_language', 'Hacia',
                 tuple(l for l in LANGUAGES if l != 'auto'))):
            grid.attach(Gtk.Label(label=label_text + ':'), 0, row, 1, 1)
            combo = Gtk.ComboBoxText()
            combo.set_hexpand(True)
            for lang in langs:
                combo.append_text(lang)
            combo.connect(
                'changed', lambda c, k=key: self._on_lang_changed(c, k))
            self._lang_combos[key] = combo
            grid.attach(combo, 1, row, 2, 1)
            row += 1

        grid.attach(Gtk.Label(label='Modelo:'), 0, row, 1, 1)
        model_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._model_combo = Gtk.ComboBoxText()
        self._model_combo.set_hexpand(True)
        self._model_combo.connect('changed', self._on_model_changed)
        model_box.pack_start(self._model_combo, True, True, 0)
        refresh_btn = Gtk.Button(label='Actualizar')
        refresh_btn.connect('clicked', lambda b: self._refresh_models())
        model_box.pack_start(refresh_btn, False, False, 0)
        grid.attach(model_box, 1, row, 2, 1)
        row += 1

        self._spins = {}
        for key, label_text, lo, hi, step, digits in (
                ('min_length', 'Largo mínimo', 1, 1000, 1, 0),
                ('max_length', 'Largo máximo', 10, 100000, 100, 0),
                ('timeout', 'Timeout (s)', 5, 3600, 5, 0),
                ('dedup_seconds', 'Dedup (s)', 0, 3600, 5, 0),
                ('temperature', 'Temperatura', 0.0, 2.0, 0.1, 2)):
            grid.attach(Gtk.Label(label=label_text + ':'), 0, row, 1, 1)
            adj = Gtk.Adjustment(value=0, lower=lo, upper=hi,
                                 step_increment=step,
                                 page_increment=step * 10)
            spin = Gtk.SpinButton(adjustment=adj, digits=digits)
            spin.set_value(float(self._cfg_value(key)))
            if digits:
                spin.connect('value-changed', lambda s, k=key:
                             self._cfg_changed(k, round(s.get_value(), 2)))
            else:
                spin.connect('value-changed', lambda s, k=key:
                             self._cfg_changed(k, s.get_value_as_int()))
            self._spins[key] = spin
            grid.attach(spin, 1, row, 1, 1)
            row += 1

        types_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        types_box.pack_start(Gtk.Label(label='Portapapeles:'),
                             False, False, 0)
        self._chk_clipboard = Gtk.CheckButton(label='CLIPBOARD')
        self._chk_primary = Gtk.CheckButton(label='PRIMARY')
        self._chk_clipboard.connect(
            'toggled', self._on_type_toggled, 'CLIPBOARD')
        self._chk_primary.connect('toggled', self._on_type_toggled, 'PRIMARY')
        types_box.pack_start(self._chk_clipboard, False, False, 0)
        types_box.pack_start(self._chk_primary, False, False, 0)
        grid.attach(types_box, 0, row, 3, 1)
        row += 1

        post_hint = Gtk.Label(
            label='Prompt de post-proceso '
                  '({lang} y {text} como placeholders):')
        post_hint.set_xalign(0.0)
        grid.attach(post_hint, 0, row, 3, 1)
        row += 1
        pscroll = Gtk.ScrolledWindow()
        pscroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        pscroll.set_size_request(-1, 90)
        self._post_view = Gtk.TextView()
        self._post_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._post_view.connect('focus-out-event', self._on_post_focus_out)
        pscroll.add(self._post_view)
        grid.attach(pscroll, 0, row, 3, 1)

        box.pack_start(grid, True, True, 0)
        hint = Gtk.Label(
            label='Los cambios se aplican al instante (hot-reload).')
        hint.set_xalign(0.0)
        box.pack_start(hint, False, False, 0)

        self._load_into_widgets()
        box.show_all()
        self._refresh_models()
        return box

    def _cfg_value(self, key):
        return load_config().get(key, DEFAULT_CONFIG.get(key))

    def _cfg_changed(self, key, value):
        if getattr(self, '_loading', False):
            return
        cfg = load_config()
        cfg[key] = value
        save_config(cfg)

    def _on_type_toggled(self, chk, ctype):
        if getattr(self, '_loading', False):
            return
        cfg = load_config()
        types = [t for t in cfg.get('clipboard_types', ['CLIPBOARD'])
                 if t != ctype]
        if chk.get_active():
            types.append(ctype)
        cfg['clipboard_types'] = types
        save_config(cfg)

    def _load_into_widgets(self):
        self._loading = True
        try:
            cfg = load_config()
            self._chk_enabled.set_active(cfg.get('enabled', True))
            self._chk_auto.set_active(cfg.get('auto_translate', True))
            self._chk_verbose.set_active(cfg.get('verbose', False))
            for key, entry in self._entries.items():
                entry.set_text(
                    str(cfg.get(key, DEFAULT_CONFIG.get(key, ''))))
            for key, combo in self._lang_combos.items():
                val = str(cfg.get(key, DEFAULT_CONFIG.get(key, '')))
                if key == 'from_language' and not val:
                    val = 'auto'
                model = combo.get_model()
                names = [model[i][0] for i in range(len(model))]
                if val not in names:
                    combo.append_text(val)
                    names.append(val)
                combo.set_active(names.index(val))
            for key, spin in self._spins.items():
                spin.set_value(
                    float(cfg.get(key, DEFAULT_CONFIG.get(key, 0))))
            types = cfg.get('clipboard_types', ['CLIPBOARD'])
            self._chk_clipboard.set_active('CLIPBOARD' in types)
            self._chk_primary.set_active('PRIMARY' in types)
            self._chk_post.set_active(cfg.get('postprocess', False))
            model = str(cfg.get('model', DEFAULT_CONFIG.get('model', '')))
            self._model_combo.append_text(model)
            self._model_combo.set_active(0)
            buf = self._post_view.get_buffer()
            buf.set_text(str(cfg.get(
                'postprocess_prompt', DEFAULT_POSTPROCESS_PROMPT)))
        finally:
            self._loading = False

    def _on_model_changed(self, combo):
        text = combo.get_active_text()
        if text:
            self._cfg_changed('model', text)

    def _on_lang_changed(self, combo, key):
        text = combo.get_active_text()
        if text is None:
            return
        if key == 'from_language' and text == 'auto':
            text = ''
        self._cfg_changed(key, text)

    def _on_post_focus_out(self, view, event):
        buf = view.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        self._cfg_changed('postprocess_prompt', text)

    def _refresh_models(self):
        def worker():
            names = []
            try:
                url = self.config['ollama_url'].rstrip('/') + '/api/tags'
                # scheme validado: solo http/https (ver _generate)
                if urlparse(url).scheme not in ('http', 'https'):
                    raise ValueError('ollama_url debe ser http/https')
                # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
                with urllib.request.urlopen(
                        urllib.request.Request(url), timeout=5) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                names = [m.get('name', '') for m in data.get('models', [])
                         if m.get('name')]
            except Exception as e:
                log('could not fetch models: %s' % e)
            GLib.idle_add(self._populate_models, names)
        threading.Thread(target=worker, daemon=True).start()

    def _populate_models(self, names):
        current = self._model_combo.get_active_text() or str(
            load_config().get('model', DEFAULT_CONFIG.get('model', '')))
        self._model_combo.remove_all()
        ordered = list(names)
        if current and current not in ordered:
            ordered.insert(0, current)
        for name in ordered:
            self._model_combo.append_text(name)
        if ordered:
            self._model_combo.set_active(
                ordered.index(current) if current in ordered else 0)
        return False