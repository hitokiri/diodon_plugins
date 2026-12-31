# -*- coding: utf-8 -*-
"""
Utilidades compartidas entre los plugins Python de Diodon.

install.sh copia este archivo a la raíz de plugins
(~/.local/share/diodon/plugins/); los plugins lo importan tras añadir
esa raíz a sys.path (ver el bootstrap en cada plugin).

Contiene el patrón de registro de comandos CLI (`diodon <accion> ...`)
que antes estaba copiado en cada plugin:

  - register_cli_action: registra una Gio.SimpleAction en la GApplication
    por defecto. NO se usa Controller.add_command_line_action() porque su
    ActionCallback es un delegate de Vala que PyGObject no sabe marshaliar
    (crashea el intérprete embebido con _arg_cache_new_for_interface);
    main.vala despacha `diodon <accion>` a cualquier acción registrada en
    la aplicación.
  - unpack_action_args: desempaqueta el parámetro 'as' (array de strings)
    que llega a esos handlers.
  - make_debounced_callback: debounce para los eventos 'changed' del
    FileMonitor de la config (una escritura puede generar varios eventos).
"""

import gi

gi.require_version('Gio', '2.0')
from gi.repository import GLib, Gio  # noqa: E402


def register_cli_action(controller, name, handler, description, log):
    """Registra `diodon <name>` como acción de la GApplication.

    controller:  Diodon.Controller (para get_command_descriptions)
    name:        nombre de la acción (ej. 'export')
    handler:     callback (action, parameter)
    description: texto para get_command_descriptions()
    log:         función de log del plugin

    Devuelve la Gio.SimpleAction creada, o None si no se pudo registrar.
    """
    try:
        app = Gio.Application.get_default()
        if app is None:
            log('no default GApplication; command unavailable')
            return None
        action = Gio.SimpleAction.new(name, GLib.VariantType.new('as'))
        action.connect('activate', handler)
        app.add_action(action)
        try:
            descs = controller.get_command_descriptions()
            descs[name] = description
        except Exception as e:
            log('could not add command description: %s' % e)
        log("command registered: 'diodon %s'" % name)
        return action
    except Exception as e:
        log('could not register app action: %s' % e)
        return None


def unpack_action_args(parameter):
    """Desempaqueta el parámetro 'as' de una acción CLI -> lista de str."""
    args = []
    try:
        if parameter is not None:
            unpacked = parameter.unpack()
            if isinstance(unpacked, (list, tuple)):
                args = [str(p) for p in unpacked]
            elif unpacked is not None:
                args = [str(unpacked)]
    except Exception:
        pass
    return args


def make_debounced_callback(fn, delay_ms=400):
    """Devuelve un callback GLib con debounce para `fn` (sin argumentos).

    Una sola escritura al archivo de config puede generar varios eventos
    'changed' de Gio.FileMonitor; el debounce agrupa la ráfaga en una
    sola ejecución de `fn` tras `delay_ms` de quietud. El callback
    resultante expone `.cancel()` para retirarlo (p.ej. al desactivar el
    plugin). Funciona también como handler de 'changed' (absorbe los
    argumentos extra del emisor).
    """
    state = {'source_id': None}

    def _run():
        state['source_id'] = None
        fn()

    def cb(*args):
        if state['source_id'] is not None:
            try:
                GLib.source_remove(state['source_id'])
            except Exception:
                pass
        state['source_id'] = GLib.timeout_add(delay_ms, _run)

    def cancel():
        if state['source_id'] is not None:
            try:
                GLib.source_remove(state['source_id'])
            except Exception:
                pass
            state['source_id'] = None

    cb.cancel = cancel
    return cb