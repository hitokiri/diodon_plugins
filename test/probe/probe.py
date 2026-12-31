# -*- coding: utf-8 -*-
"""Plugin minimo de diagnostico: solo Peas.Activatable, sin importar Diodon."""

import gi

gi.require_version('Peas', '1.0')
from gi.repository import GObject, Peas  # noqa: E402

LOG = '/tmp/probe.log'


class ProbePlugin(GObject.Object, Peas.Activatable):
    __gtype_name__ = 'ProbePlugin'

    object = GObject.Property(type=GObject.Object)

    def do_activate(self):
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write('PROBE ACTIVATED, object=%r\n' % (self.object,))

    def do_deactivate(self):
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write('PROBE DEACTIVATED\n')

    def do_update_state(self):
        pass