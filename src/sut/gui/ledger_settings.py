"""Qt rule version editor and ledger export."""
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from .ledger_widgets import label
from .ledger_entries import yuan

RULE_GROUPS = {
    '正餐与普通积分': {
        'breakfast_budget_cents': ('早餐预算（元）', 'money'),
        'lunch_budget_cents': ('午餐预算（元）', 'money'),
        'dinner_budget_cents': ('晚餐预算（元）', 'money'),
        'points_per_yuan': ('每元对应的普通积分', 'decimal'),
        'normal_meal_event_cap': ('每餐事件扣分上限', 'decimal'),
        'normal_daily_earn_cap': ('每日普通积分获取上限', 'decimal'),
        'positive_decay_rate': ('正余额结转系数（如 0.8）', 'decimal'),
        'negative_growth_rate': ('负余额结转系数（如 1.2）', 'decimal'),
        'normal_debt_floor': ('普通积分欠分下限', 'decimal'),
        'weekly_debt_reset': ('每周欠分归零', 'bool'),
    },
    '运动积分': {
        'freestyle_points_per_100m': ('自由泳每百米积分', 'decimal'),
        'breaststroke_points_per_100m': ('蛙泳每百米积分', 'decimal'),
        'running_points_per_lap': ('跑步每圈积分', 'decimal'),
        'cycling_points_per_km': ('骑行每公里积分', 'decimal'),
    },
    '高级积分与连续上报': {
        'premium_swimming_threshold_m': ('自由泳达标距离（米）', 'int'),
        'premium_breaststroke_threshold_m': ('蛙泳达标距离（米）', 'optional_int'),
        'premium_running_threshold_laps': ('跑步达标圈数', 'int'),
        'premium_cycling_threshold_km': ('骑行达标距离（公里）', 'decimal'),
        'premium_cap': ('高级积分持有上限', 'int'),
        'premium_valid_days': ('高级积分有效天数', 'int'),
        'premium_first_price_threshold_cents': ('第一档价格门槛（元）', 'money'),
        'premium_second_price_threshold_cents': ('第二档价格门槛（元）', 'money'),
        'premium_first_cost': ('第一档消耗高级积分', 'int'),
        'premium_second_cost': ('第二档消耗高级积分', 'int'),
        'streak_reward_enabled': ('启用连续上报奖励', 'bool'),
        'streak_days_required': ('连续上报奖励所需天数', 'int'),
    },
}


class LedgerSettingsPanel(QWidget):
    def __init__(self, store, on_change=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.on_change = on_change or (lambda: None)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        self.export_button = QPushButton('导出账本 JSON', clicked=self.export_json)
        toolbar.addWidget(self.export_button)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        rule_dates = QFormLayout()
        self.effective_edit = QDateEdit(QDate(store.today()), calendarPopup=True, displayFormat='yyyy-MM-dd')
        self.effective_edit.setMinimumDate(QDate(1, 1, 1))
        rule_dates.addRow('规则生效日期', self.effective_edit)
        self.active_version = label('')
        rule_dates.addRow('该日期采用的版本', self.active_version)
        self.version_list = QComboBox()
        rule_dates.addRow('已保存版本', self.version_list)
        layout.addLayout(rule_dates)
        layout.addWidget(label('选择生效日期以载入当日规则。保存修改会创建新版本。已保存版本可用于查看过去的规则。'))

        self.fields = {}
        self.field_types = {}
        self.field_labels = {}
        for title, rows in RULE_GROUPS.items():
            group = QGroupBox(title)
            form = QFormLayout(group)
            for key, (name, kind) in rows.items():
                self._add_field(form, key, name, kind)
            layout.addWidget(group)
        self.extra_group = QGroupBox('其他规则参数')
        self.extra_form = QFormLayout(self.extra_group)
        self.extra_group.hide()
        layout.addWidget(self.extra_group)

        buttons = QHBoxLayout()
        self.save_button = QPushButton('保存新规则版本', clicked=self.save_rules)
        self.reload_button = QPushButton('重新载入当日规则', clicked=self._load_effective)
        for button in (self.save_button, self.reload_button):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.status = label('')
        layout.addWidget(self.status)
        layout.addStretch(1)
        self._baseline = {}
        self._viewing_version = False
        self.effective_edit.dateChanged.connect(self._load_effective)
        self.version_list.activated.connect(self._view_version)
        self._load_effective()

    def _add_field(self, form, key, name, kind):
        widget = QCheckBox() if kind == 'bool' else QLineEdit()
        if kind == 'optional_int':
            widget.setPlaceholderText('留空则沿用自由泳门槛')
        form.addRow(name, widget)
        self.fields[key] = widget
        self.field_types[key] = kind
        self.field_labels[key] = name

    def _show_values(self, values):
        for key, value in values.items():
            if key in self.fields:
                continue
            kind = 'bool' if isinstance(value, bool) else 'int' if isinstance(value, int) else 'decimal'
            self._add_field(self.extra_form, key, key, kind)
        self.extra_group.setVisible(self.extra_form.rowCount() > 0)
        for key, widget in self.fields.items():
            present = key in values or self.field_types[key] == 'optional_int'
            widget.setEnabled(present and not self._viewing_version)
            value = values.get(key)
            if isinstance(widget, QCheckBox):
                widget.setChecked(bool(value))
            else:
                text = '' if value is None else yuan(value) if self.field_types[key] == 'money' else str(value)
                widget.setText(text)
        self._baseline = self._raw_values()
        self.save_button.setEnabled(not self._viewing_version)

    def _load_versions(self, day):
        self.version_list.clear()
        self.version_list.addItem('选择版本查看…', None)
        versions = sorted(self.store.rule_versions(), key=lambda row: (str(row['effective_date']), row['version']))
        active = None
        for row in versions:
            text = f"v{row['version']} · {row['effective_date']}"
            self.version_list.addItem(text, row)
            if str(row['effective_date']) <= day.isoformat():
                active = text
        self.active_version.setText(active or '默认规则')

    def _load_effective(self, *_):
        try:
            day = self.effective_edit.date().toPython()
            self._viewing_version = False
            self._load_versions(day)
            self._show_values(self.store.rules(day))
            self.status.clear()
        except Exception as exc:
            self.save_button.setEnabled(False)
            self.status.setText(f'无法读取规则：{exc}')

    def _view_version(self, index):
        row = self.version_list.itemData(index)
        if row is None:
            self._load_effective()
            return
        self._viewing_version = True
        self._show_values(row['rules'])
        self.status.setText(f"正在查看 v{row['version']}（{row['effective_date']}）。选择生效日期或重新载入以编辑当日规则。")

    def _raw_values(self):
        return {key: widget.isChecked() if isinstance(widget, QCheckBox) else widget.text().strip()
                for key, widget in self.fields.items()}

    def _parse(self, key, raw):
        kind = self.field_types[key]
        if kind == 'bool':
            return raw
        if kind == 'optional_int' and not raw:
            return None
        try:
            value = Decimal(raw)
            if not value.is_finite():
                raise InvalidOperation
            if kind == 'money':
                value *= 100
            if kind in ('money', 'int', 'optional_int'):
                if value != value.to_integral_value():
                    raise InvalidOperation
                return int(value)
        except (InvalidOperation, ValueError, OverflowError):
            raise ValueError(f'{self.field_labels[key]}的格式无效。') from None
        return value

    def refresh(self):
        if not self._viewing_version and (not self._baseline or self._raw_values() == self._baseline):
            message = self.status.text()
            self._load_effective()
            if message and not self.status.text():
                self.status.setText(message)

    def save_rules(self):
        if self._viewing_version:
            return
        try:
            patch = {key: self._parse(key, value) for key, value in self._raw_values().items()
                     if value != self._baseline.get(key)}
            if not patch:
                self.status.setText('规则没有修改。')
                return
            day = self.effective_edit.date().toPython()
            version = self.store.save_rules(day, patch)
        except Exception as exc:
            self.status.setText(f'保存规则失败：{exc}')
            return
        self._load_effective()
        self.status.setText(f'已保存规则 v{version}，自 {day} 生效。')
        self.on_change()

    def export_json(self):
        selected, _ = QFileDialog.getSaveFileName(self, '导出账本 JSON', 'health-ledger.json', 'JSON 文件 (*.json)')
        if not selected:
            return
        destination = Path(selected)
        if not destination.suffix:
            destination = destination.with_suffix('.json')
        try:
            live_file = getattr(self.store, 'path', None)
            if live_file is not None and destination.resolve() == Path(live_file).resolve():
                raise ValueError('请选择与账本数据库不同的文件。')
            self.store.export_json(destination)
        except Exception as exc:
            self.status.setText(f'导出失败：{exc}')
            return
        self.status.setText(f'已导出账本 JSON 至 {destination}')
