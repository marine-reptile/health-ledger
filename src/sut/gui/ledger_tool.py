"""Independent health ledger tool and its local browser entry point."""
from pathlib import Path
from datetime import date

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QVBoxLayout, QWidget

class LedgerTool(QWidget):
    def __init__(self, path, notify, *, store=None):
        super().__init__()
        self.notify = notify
        self._ledger_path = Path(path)
        self._ledger_store = store
        self._ledger_web = None
        self._ledger_day = None
        self._ledger_stamp = None
        self.health_panel = None
        QVBoxLayout(self).setContentsMargins(0, 0, 0, 0)

    def activate(self):
        try:
            if self.health_panel is None:
                from .health_panel import HealthPanel

                store = self._get_ledger_store()
                self.refresh_clock(active=False)
                self.health_panel = HealthPanel(store, self.toggle_ledger_web)
                self.layout().addWidget(self.health_panel)
            else:
                self.health_panel.refresh()
        except Exception as exc:
            self.notify(f"无法打开账本：{exc}", 10000)

    def shutdown(self):
        if self._ledger_web is not None:
            try:
                self._ledger_web.stop()
            except Exception as exc:
                self.notify(f"关闭浏览器账本失败：{exc}")
            finally:
                self._ledger_web = None

    def _set_browser_button(self, text):
        if self.health_panel is not None:
            self.health_panel.web_button.setText(text)

    def toggle_ledger_web(self) -> None:
        """Start/stop the opt-in local browser UI; never expose it on the LAN."""
        if self._ledger_web is not None and self._ledger_web.running:
            self._ledger_web.stop()
            self._ledger_web = None
            self._set_browser_button("在浏览器中打开")
            self.notify("浏览器账本已关闭", 4000)
            return
        self.open_ledger_web()

    def _get_ledger_store(self):
        if self._ledger_store is None:
            from sut.health_ledger.store import LedgerStore
            self._ledger_store = LedgerStore(self._ledger_path)
        return self._ledger_store

    def today_records(self):
        if self._ledger_store is None and not self._ledger_path.is_file():
            return date.today(), []
        store = self._get_ledger_store()
        day = store.today()
        return day, store.records(day, day)

    def refresh_clock(self, *, active):
        if self._ledger_store is None and not self._ledger_path.is_file():
            return
        store = self._get_ledger_store()
        today = store.today()
        if today != self._ledger_day:
            store.catch_up()
            previous, self._ledger_day = self._ledger_day, today
            if self.health_panel:
                picker = self.health_panel.date_edit
                follow_today = picker.date().toPython() == previous
                picker.setMaximumDate(QDate(today))
                if follow_today:
                    picker.setDate(QDate(today))
        if self.health_panel and active:
            path = getattr(store, 'path', None)
            stamp = Path(path).stat().st_mtime_ns if path else None
            if stamp != self._ledger_stamp:
                self.health_panel.refresh()
                self._ledger_stamp = stamp

    def open_ledger_web(self) -> None:
        try:
            from sut.health_ledger.web import LedgerWeb
            if self._ledger_web is None:
                self._ledger_web = LedgerWeb(self._get_ledger_store())
            url = self._ledger_web.start()
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl
            if not QDesktopServices.openUrl(QUrl(url)):
                self.notify(f"浏览器账本已启动：{url}", 10000)
            else:
                self.notify("浏览器账本已在本机浏览器打开", 5000)
            self._set_browser_button("关闭浏览器账本")
        except Exception as exc:
            self.notify(f"无法启动浏览器账本：{exc}", 10000)
