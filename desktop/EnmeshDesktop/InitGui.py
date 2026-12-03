"""Start the Enmesh edit bridge when the FreeCAD desktop starts."""

import importlib.util
import os
from pathlib import Path
import sys

from PySide import QtCore, QtWidgets
import FreeCAD as App
import FreeCADGui as Gui

_module_dir = Path(sys._getframe().f_code.co_filename).resolve().parent
_spec = importlib.util.spec_from_file_location("enmesh_desktop_bridge", _module_dir / "bridge.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
DesktopBridge = _module.DesktopBridge


_exchange = os.environ.get("ENMESH_DESKTOP_EXCHANGE")
if _exchange:
    def _notify(message, error=False, gui=Gui, widgets=QtWidgets, core=QtCore):
        window = gui.getMainWindow()
        if window is None:
            print("Enmesh desktop: " + message)
            return
        window.statusBar().showMessage(message, 30000 if error else 10000)
        if error:
            dialog = widgets.QMessageBox(window)
            dialog.setWindowTitle("Enmesh Studio")
            dialog.setText(message)
            dialog.setAttribute(core.Qt.WA_DeleteOnClose)
            dialog.show()

    _bridge = DesktopBridge(
        Path(_exchange), Path(App.getUserAppDataDir()) / "EnmeshDesktop" / "working",
        lambda path, app=App: app.openDocument(str(path)), _notify)

    class _SaveObserver:
        def __init__(self, bridge):
            self.bridge = bridge

        def slotFinishSaveDocument(self, document, filename):
            self.bridge.saved(document, filename)

        def slotDeletedDocument(self, document):
            self.bridge.closed(document)

    _observer = _SaveObserver(_bridge)
    App.addDocumentObserver(_observer)
    _timer = QtCore.QTimer()
    _timer.timeout.connect(_bridge.scan_requests)
    _timer.timeout.connect(_bridge.scan_acknowledgement)
    _timer.start(1500)

    App._enmesh_desktop_gui_state = {"bridge": _bridge, "observer": _observer,
                                     "timer": _timer}
    App._enmesh_desktop_gui_started = True
