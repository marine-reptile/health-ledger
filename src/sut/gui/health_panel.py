"""Native health ledger workspace backed by the ledger store."""
from datetime import date, timedelta
from decimal import Decimal

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QAbstractItemView, QDateEdit, QHBoxLayout, QScrollArea, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .ledger_widgets import MetricCard, button, card_layout, label
from .ledger_entries import EntryPanel, HEALTH_GUIDANCE, KINDS, KIND_LABELS, SPORTS, distance_text, yuan
from .ledger_history import HistoryPanel
from .ledger_settings import LedgerSettingsPanel


TRANSACTION_NAMES = {
    'normal_exercise_earned': '运动获得', 'normal_meal_spent': '饮食扣除', 'normal_decay': '日终衰减',
    'normal_debt_growth': '日终欠分调整', 'weekly_debt_reset': '每周欠分归零', 'premium_earned': '高级积分获得',
    'premium_spent': '高级积分扣除', 'premium_expired': '高级积分过期', 'manual_adjustment': '手动调整',
    'premium_shortfall': '高级积分缺口',
}
SOURCE_NAMES = {
    'exercise_session': '运动场次', 'meal_event': '餐次', 'ledger_streak': '连续上报',
    'daily_settlement': '日结', 'weekly_reset': '周结', 'manual': '手动',
}


class HealthPanel(QWidget):
    DAILY, LEDGER, HISTORY, SETTINGS = range(4)

    def __init__(self, store, open_web, parent=None):
        super().__init__(parent)
        self.store = store
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        header = QHBoxLayout()
        header.addWidget(label('健康与消费账本', 'pageTitle'), 1)
        self.web_button = button('在浏览器中打开', open_web)
        header.addWidget(self.web_button)
        header.addWidget(button('刷新', self.refresh))
        layout.addLayout(header)

        self.date_toolbar = QWidget()
        toolbar = QHBoxLayout(self.date_toolbar)
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.addWidget(label('账本日期'))
        today = QDate(store.today())
        self.date_edit = QDateEdit(today, displayFormat='yyyy-MM-dd', calendarPopup=True, maximumDate=today)
        toolbar.addWidget(self.date_edit)
        toolbar.addWidget(button('今天', self._go_today))
        toolbar.addStretch()
        layout.addWidget(self.date_toolbar)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.panels = {}
        self.entries = {}
        for title in ('每日上报', '积分账本', '历史统计', '设置'):
            host = QWidget()
            QVBoxLayout(host)
            self.tabs.addTab(host, title)
        self.entry_tabs = QTabWidget()
        self.tabs.widget(self.DAILY).layout().addWidget(self.entry_tabs, 1)
        for kind in KINDS:
            scroll = QScrollArea(widgetResizable=True)
            self.entry_tabs.addTab(scroll, KIND_LABELS[kind])
        self._build_ledger(self.tabs.widget(self.LEDGER).layout())
        self.feedback = label('')
        layout.addWidget(self.feedback)

        self.date_edit.dateChanged.connect(self.refresh)
        self.tabs.currentChanged.connect(self.refresh)
        self.entry_tabs.currentChanged.connect(self._entry_tab_changed)
        self.refresh()

    def _go_today(self):
        today = QDate(self.store.today())
        self.date_edit.setMaximumDate(today)
        self.date_edit.setDate(today)

    def _build_ledger(self, layout):
        cards = QHBoxLayout()
        self.metrics = {}
        for key, title in (('p', '普通积分 P'), ('h', '高级积分 H'), ('yuan', '饮食消费（元）')):
            card = MetricCard(title)
            cards.addWidget(card, 1)
            self.metrics[key] = card.value
        layout.addLayout(cards)
        card, details = card_layout()
        self.status = label('', 'sectionTitle')
        self.settlement = label('')
        self.premium = label('')
        self.week = label('')
        self.weight = label('')
        for field in (self.status, self.settlement, self.premium, self.week, self.weight, label(HEALTH_GUIDANCE)):
            details.addWidget(field)
        layout.addWidget(card)

        layout.addWidget(label('所选日期的积分流水', 'sectionTitle'))
        self.transaction_status = label('')
        layout.addWidget(self.transaction_status)
        self.transaction_table = QTableWidget()
        self.transaction_table.setColumnCount(7)
        self.transaction_table.setHorizontalHeaderLabels(('日期', '积分', '类型', '变动量', '来源', '版本', '状态'))
        self.transaction_table.setAlternatingRowColors(True)
        self.transaction_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.transaction_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.transaction_table.verticalHeader().hide()
        self.transaction_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.transaction_table, 1)

    def refresh(self, *_):
        try:
            index = self.tabs.currentIndex()
            self.date_toolbar.setVisible(index in (self.DAILY, self.LEDGER))
            day = self.date_edit.date().toPython()
            self._dashboard(day, load_transactions=index == self.LEDGER)
            if index == self.DAILY:
                self._entry(day)
            elif index in (self.HISTORY, self.SETTINGS):
                if index not in self.panels:
                    self._load_tab(index, day)
                else:
                    self.panels[index].refresh()
            self.feedback.clear()
        except Exception as exc:
            self.feedback.setText(f'无法读取账本：{exc}')

    def _entry_tab_changed(self, *_):
        if self.tabs.currentIndex() == self.DAILY:
            self.refresh()

    def _entry(self, day):
        index = self.entry_tabs.currentIndex()
        kind = KINDS[index]
        panel = self.entries.get(kind)
        if panel is None:
            panel = EntryPanel(self.store, kind, self._records_changed, shared_date=True)
            self.entries[kind] = panel
            self.entry_tabs.widget(index).setWidget(panel)
        if panel.day_value != day:
            panel.set_day(day)
        else:
            panel.refresh()

    def _records_changed(self):
        try:
            self._dashboard(self.date_edit.date().toPython(), load_transactions=False)
            self.feedback.clear()
        except Exception as exc:
            self.feedback.setText(f'无法刷新积分：{exc}')

    def _load_tab(self, index, day):
        if index == self.HISTORY:
            panel = HistoryPanel(self.store)
            panel.set_day(day)
            panel.edit_day_requested.connect(self._edit_day)
        else:
            panel = LedgerSettingsPanel(self.store, self.refresh)
        self.panels[index] = panel
        scroll = QScrollArea(widgetResizable=True)
        scroll.setWidget(panel)
        self.tabs.widget(index).layout().addWidget(scroll)

    def _edit_day(self, day):
        self.date_edit.setDate(QDate(day))
        self.tabs.setCurrentIndex(self.DAILY)

    def _dashboard(self, day, *, load_transactions):
        summary = self.store.day(day)
        self.metrics['p'].setText(str(summary.get('points_p', summary.get('closing_normal_balance', '—'))))
        self.metrics['h'].setText(str(summary.get('points_h', summary.get('closing_premium_balance', '—'))))
        self.metrics['yuan'].setText(yuan(summary.get('total_food_spending')))
        settled = bool(summary.get('settled'))
        self.status.setText('已结算' if settled else '未结算 · 日终自动结算 · 当前为预估')
        self.settlement.setText(
            f"普通积分 · 日初 {summary.get('opening_normal_balance', '—')} P · "
            f"日终计算值 {summary.get('closing_normal_balance', '—')} P · 次日结转 {summary.get('next_normal_balance', '—')} P · "
            f"规则版本 {summary.get('rule_version', '—')}"
        )
        self.premium.setText(
            f"高级积分 · 获得 {summary.get('premium_points_earned', '—')} H · "
            f"扣除 {summary.get('premium_points_spent', '—')} H · 过期 {summary.get('premium_points_expired', '—')} H · "
            f"缺口 {summary.get('premium_shortfall', '—')} H"
        )
        monday = (day - timedelta(days=day.weekday())).isoformat()
        distances = dict.fromkeys(SPORTS, Decimal(0))
        weight = None
        for record in self.store.records(date.min, day):
            if record['kind'] == 'health' and record.get('weight_kg') is not None:
                weight = record
            elif record['kind'] == 'exercise' and record['date'] >= monday:
                for key, value in (record.get('distances') or {}).items():
                    if key in distances:
                        distances[key] += Decimal(str(value))
        self.week.setText('本周运动（截至所选日期） · ' + ' · '.join(
            f'{name} {distance_text(distances[key])} {unit}' for key, (name, unit, _) in SPORTS.items()
        ))
        self.weight.setText(f"最近体重 · {weight['weight_kg']:g} kg（{weight['date']}）" if weight else '最近体重 · 尚无记录')
        if load_transactions:
            self._transactions(day, settled)

    def _transactions(self, day, settled):
        pending = not settled and day == self.store.today()
        fetch = getattr(self.store, 'transactions', None)
        self.transaction_table.setRowCount(0)
        if fetch is None:
            self.transaction_status.setText('无法获取积分流水')
            return
        if pending:
            rows = fetch(day, day, include_pending=True)
        else:
            rows = fetch(day, day)
        state = '待结算预览' if pending else '已结算'
        self.transaction_status.setText(('当天流水为预估，结算后确认。' if pending else '') if rows else '当天暂无积分流水')
        self.transaction_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            kind = row.get('transaction_type', '')
            source = row.get('source_type', '')
            amount = f"缺 {row['missing_amount']}" if 'missing_amount' in row else row.get('amount', '')
            values = (row.get('date', day), row.get('points_type', ''), TRANSACTION_NAMES.get(kind, kind),
                      amount, SOURCE_NAMES.get(source, source), row.get('rule_version', '—'), state)
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 4 and row.get('source_id'):
                    item.setToolTip(str(row['source_id']))
                self.transaction_table.setItem(index, column, item)
        self.transaction_table.resizeColumnsToContents()
