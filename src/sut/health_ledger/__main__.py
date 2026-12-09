"""Run the health ledger in its own desktop window or loopback browser."""
import argparse
import sys
from pathlib import Path


def run_gui(path):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMainWindow
    from sut.gui.ledger_tool import LedgerTool

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("HealthLedger")
    window = QMainWindow()
    window.setWindowTitle("健康账本")
    window.resize(1040, 740)
    ledger = LedgerTool(path, window.statusBar().showMessage)
    window.setCentralWidget(ledger)
    ledger.activate()
    timer = QTimer(window)
    timer.timeout.connect(lambda: ledger.refresh_clock(active=True))
    timer.start(2000)
    app.aboutToQuit.connect(ledger.shutdown)
    window.show()
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description="健康账本")
    parser.add_argument("--database", type=Path, default=Path("data/health_ledger.sqlite"))
    parser.add_argument("--browser", action="store_true", help="Start the local browser interface.")
    args = parser.parse_args()
    if not args.browser:
        return run_gui(args.database)

    import threading
    import webbrowser
    from .store import LedgerStore
    from .web import LedgerWeb

    with LedgerWeb(LedgerStore(args.database)) as web:
        print(web.url, flush=True)
        webbrowser.open(web.url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
