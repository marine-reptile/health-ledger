"""Qt editors of raw ledger records and store-backed previews."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDoubleSpinBox, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSpinBox, QVBoxLayout, QWidget,
)

from .ledger_widgets import label

KINDS = ('food', 'exercise', 'health')
KIND_LABELS = {'food': '饮食', 'exercise': '运动', 'health': '健康'}
MEALS = {'breakfast': '早餐', 'lunch': '午餐', 'dinner': '晚餐', 'extra': '加餐'}
FOOD_CATEGORIES = {
    'main_food': '正餐', 'sweet_drink': '含糖饮料', 'sugar_free_drink': '无糖饮料',
    'snack': '零食', 'dessert': '甜点', 'late_night_food': '夜宵', 'other_extra': '其他额外饮食',
    'essential_nutrition': '必要营养',
}
EVENT_TYPES = {
    '': '普通', 'social_meal': '社交聚餐', 'celebration': '庆祝聚餐', 'necessary_meal': '必要用餐',
    'reimbursed_meal': '报销用餐', 'other': '其他',
}
QUICK_ACTIONS = {
    '早餐': ('breakfast', 'main_food'), '午餐': ('lunch', 'main_food'), '晚餐': ('dinner', 'main_food'),
    '饮料': ('extra', 'sweet_drink'), '零食': ('extra', 'snack'), '其他': ('extra', 'other_extra'),
}
SPORTS = {
    'freestyle_swimming': ('自由泳', '米', 1), 'breaststroke_swimming': ('蛙泳', '米', 1),
    'running': ('跑步', '米', 1), 'cycling': ('骑行', '公里', 2),
}
SYMPTOMS = {'calf_cramp': '小腿抽筋', 'ankle_pain': '脚踝疼痛', 'ankle_swelling': '脚踝肿胀'}
HEALTH_GUIDANCE = '积分仅用于记录。若运动时出现不适，可暂停相关运动。症状持续或加重时，可咨询医疗专业人员。'


def yuan(cents):
    if cents is None:
        return '—'
    cents = int(cents)
    whole, fraction = divmod(abs(cents), 100)
    return f'{"-" if cents < 0 else ""}{whole}.{fraction:02d}'


def distance_text(value):
    text = format(Decimal(str(value)), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


class EntryPanel(QWidget):
    def __init__(self, store, kind, on_change=None, parent=None, *, shared_date=False):
        super().__init__(parent)
        if kind not in KINDS:
            raise ValueError(f'unsupported ledger kind: {kind}')
        self.store = store
        self.kind = kind
        self.on_change = on_change or (lambda: None)
        self.day_value = store.today()
        self.current_id = None
        self.current_records = []
        self._selected_record = {}
        self.preview_timer = QTimer(self, singleShot=True, interval=120)
        self.preview_timer.timeout.connect(self._update_preview)
        self._build(shared_date)
        self.set_day(self.day_value)

    def _build(self, shared_date):
        root = QVBoxLayout(self)
        self.day_edit = QDateEdit(calendarPopup=True, displayFormat='yyyy-MM-dd')
        self.day_edit.dateChanged.connect(lambda value: self.set_day(value.toPython()))
        root.addWidget(self.day_edit)
        self.day_edit.setVisible(not shared_date)
        self.preview_label = label('')
        root.addWidget(self.preview_label)

        self.form_box = QGroupBox('新建记录')
        self.form = QFormLayout(self.form_box)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.fields = {}
        self._build_fields()
        root.addWidget(self.form_box)
        self.warning_label = label('')
        root.addWidget(self.warning_label)
        self.health_note = label('')
        root.addWidget(self.health_note)
        if self.kind != 'food':
            self.health_note.setText(HEALTH_GUIDANCE)

        actions = QHBoxLayout()
        self.save_button = QPushButton('保存', clicked=self.save_record)
        self.delete_button = QPushButton('删除当前', clicked=self.delete_record)
        if self.kind == 'health':
            self.clear_button = QPushButton('重置', clicked=lambda: self.set_day(self.day_value))
        else:
            self.clear_button = QPushButton('新建', clicked=self.clear_form)
        for widget in (self.save_button, self.delete_button, self.clear_button):
            actions.addWidget(widget)
        actions.addStretch(1)
        root.addLayout(actions)

        self.history = QListWidget(alternatingRowColors=True)
        self.history.currentItemChanged.connect(self._select_item)
        self.history.setMinimumHeight(125)
        root.addWidget(QLabel('当天记录（选择后可修改或删除）'))
        root.addWidget(self.history, 1)

    def _track(self, key, widget):
        self.fields[key] = widget
        if isinstance(widget, QCheckBox):
            signal = widget.toggled
        elif isinstance(widget, QComboBox):
            signal = widget.currentIndexChanged
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            signal = widget.valueChanged
        else:
            signal = widget.textChanged
        signal.connect(self._form_changed)
        return widget

    def _add(self, key, name, widget):
        self.form.addRow(name, self._track(key, widget))

    @staticmethod
    def _combo(values):
        box = QComboBox()
        for key, name in values.items():
            box.addItem(name, key)
        return box

    @staticmethod
    def _number(decimals=0, *, maximum=1_000_000, minimum=0, optional=False):
        box = QDoubleSpinBox(decimals=decimals, minimum=minimum, maximum=maximum)
        if optional:
            box.setSpecialValueText('未填写')
        return box

    def _build_fields(self):
        if self.kind == 'food':
            quick = self._combo({'': '选择…', **{name: name for name in QUICK_ACTIONS}})
            self._add('quick_action', '快捷项', quick)
            quick.currentIndexChanged.connect(self._apply_food_quick_action)
            self._add('meal_type', '餐次', self._combo(MEALS))
            event_row = QHBoxLayout()
            event = QComboBox(editable=True, insertPolicy=QComboBox.InsertPolicy.NoInsert)
            event.lineEdit().setPlaceholderText('留空创建独立餐次，或选择当天已有餐次')
            self._track('meal_event_id', event)
            event.lineEdit().textChanged.connect(self._form_changed)
            event_row.addWidget(event, 1)
            self.new_event_button = QPushButton('新餐次', clicked=event.clearEditText)
            event_row.addWidget(self.new_event_button)
            self.form.addRow('餐次事件', event_row)
            self._add('food_name', '食物', QLineEdit())
            self._add('category', '类别', self._combo(FOOD_CATEGORIES))
            # The model stores integer cents. The widget edits exactly two decimal digits in yuan.
            self._add('amount_yuan', '金额（元）', self._number(2))
            self._add('quantity', '数量', self._number(6, minimum=0.000001))
            self._add('estimated_sugar_g', '估算糖（g）', self._number(1, minimum=-0.1, optional=True))
            self._add('estimated_calories', '估算热量（kcal）', self._number(1, minimum=-0.1, optional=True))
            self._add('points_exempt', '免积分', QCheckBox())
            self._add('exemption_reason', '豁免原因', QLineEdit())
            self._add('event_type', '事件类型', self._combo(EVENT_TYPES))
            self._add('time', '时间（HH:mm）', QLineEdit())
        elif self.kind == 'exercise':
            for key, (name, unit, places) in SPORTS.items():
                self._add(f'distance_{key}', f'{name}（{unit}）', self._number(places))
            self._add('running_laps', '另计跑道圈数（每圈 400 米）', self._number(1))
            self._add('start_time', '开始（HH:mm）', QLineEdit())
            self._add('end_time', '结束（HH:mm）', QLineEdit())
            self._add('intensity', '强度', self._combo({'': '未填写', '低': '低', '中': '中', '高': '高'}))
            self._add('duration_minutes', '时长（分钟）', QSpinBox(maximum=1440))
        else:
            self._add('weight_kg', '体重（kg）', self._number(1, maximum=500, optional=True))
            self._add('sleep_hours', '睡眠（小时）', self._number(1, minimum=-0.1, maximum=24, optional=True))
            for key, name in SYMPTOMS.items():
                self._add(key, name, QCheckBox())
            fatigue = QSpinBox(minimum=-1, maximum=10, specialValueText='未填写')
            self._add('fatigue_level', '疲劳等级（0–10）', fatigue)
            self._add('other_symptom', '其他症状', QLineEdit())
        self._add('notes', '备注', QLineEdit())

    def set_day(self, day: date):
        self.day_value = day
        with QSignalBlocker(self.day_edit):
            self.day_edit.setMaximumDate(QDate(self.store.today()))
            self.day_edit.setDate(QDate(day))
        self.clear_form()
        self.refresh()
        if self.kind == 'health' and self.history.count():
            self.history.setCurrentRow(0)

    def refresh(self):
        self.current_records = [record for record in self.store.records(self.day_value, self.day_value)
                                if record['kind'] == self.kind]
        self._refresh_list()
        self._update_preview()

    def _refresh_list(self):
        with QSignalBlocker(self.history):
            self.history.clear()
            for record in self.current_records:
                item = QListWidgetItem(self._summary(record))
                item.setData(Qt.ItemDataRole.UserRole, record)
                self.history.addItem(item)
                if record['id'] == self.current_id:
                    self.history.setCurrentItem(item)
        if self.kind == 'food':
            event = self.fields['meal_event_id']
            with QSignalBlocker(event), QSignalBlocker(event.lineEdit()):
                text = event.currentText()
                events = dict.fromkeys(r['meal_event_id'] for r in self.current_records if r.get('meal_event_id'))
                event.clear()
                event.addItems(events)
                event.setEditText(text)

    def _summary(self, record):
        if self.kind == 'food':
            title = record.get('food_name') or '饮食'
            event = str(record.get('meal_event_id') or '')
            meal = MEALS.get(record.get('meal_type'), '餐次')
            return f"{record.get('time') or ''}  {meal} · {title} · {yuan(record.get('amount_cents'))} 元 · 餐次 {event[:8] or '—'}"
        if self.kind == 'exercise':
            distances = record.get('distances') or {}
            parts = [f'{name} {distance_text(distances[key])} {unit}' for key, (name, unit, _) in SPORTS.items()
                     if Decimal(str(distances.get(key) or 0))]
            return f"{record.get('start_time') or ''}  " + (' · '.join(parts) or '运动记录')
        return ' · '.join(f'{name} {record[key]}{unit}' for key, name, unit in (
            ('weight_kg', '体重', ' kg'), ('sleep_hours', '睡眠', ' h'), ('fatigue_level', '疲劳', '/10'),
        ) if record.get(key) is not None) or '健康记录'

    def _select_item(self, item, _previous=None):
        if item is None:
            return
        record = item.data(Qt.ItemDataRole.UserRole)
        self._selected_record = record
        self.current_id = record['id']
        self.form_box.setTitle(f'编辑记录 #{self.current_id[:8]}')
        distances = record.get('distances') or {}
        for key, widget in self.fields.items():
            if key.startswith('distance_'):
                value = distances.get(key.removeprefix('distance_'))
            elif key == 'amount_yuan':
                value = Decimal(record.get('amount_cents') or 0) / 100
            else:
                value = record.get(key)
            with QSignalBlocker(widget):
                self._set_value(key, widget, value)
        if self.kind == 'exercise':
            self._loaded_distances = {key: self.fields[f'distance_{key}'].value() for key in SPORTS}
        self.delete_button.setEnabled(True)
        self._form_changed()

    @staticmethod
    def _set_value(key, widget, value):
        if isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QComboBox):
            if widget.isEditable():
                widget.setEditText(str(value or ''))
            else:
                index = widget.findData(value)
                if index < 0 and value is not None:
                    widget.addItem(str(value), value)
                    index = widget.count() - 1
                widget.setCurrentIndex(max(0, index))
        elif isinstance(widget, QSpinBox):
            widget.setValue(widget.minimum() if value is None else int(value))
        elif isinstance(widget, QDoubleSpinBox):
            if value is None:
                value = 1 if key == 'quantity' else widget.minimum()
            widget.setValue(float(value))
        elif isinstance(widget, QLineEdit):
            widget.setText(str(value or ''))

    def _apply_food_quick_action(self, index):
        action = self.fields['quick_action'].itemData(index)
        if action in QUICK_ACTIONS:
            for key, value in zip(('meal_type', 'category'), QUICK_ACTIONS[action]):
                self.fields[key].setCurrentIndex(self.fields[key].findData(value))

    def _form_changed(self, *_):
        self.warning_label.clear()
        if self.kind == 'health':
            self._update_health_note()
        self.preview_timer.start()

    def _update_health_note(self):
        if self.kind == 'food':
            return
        guidance = HEALTH_GUIDANCE
        if self.kind == 'exercise':
            records = self.store.records(self.day_value, self.day_value)
            if any(record['kind'] == 'health' and any(record.get(key) for key in SYMPTOMS) for record in records):
                guidance = '当天记录了身体不适。' + guidance
        elif any(self.fields[key].isChecked() for key in SYMPTOMS):
            guidance = '已勾选身体不适。' + guidance
        self.health_note.setText(guidance)

    @staticmethod
    def _value(widget):
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, QComboBox):
            return widget.currentText().strip() if widget.isEditable() else widget.currentData()
        if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            return None if widget.specialValueText() and widget.value() == widget.minimum() else widget.value()
        return widget.text().strip()

    def _record(self):
        record = dict(self._selected_record, id=self.current_id or self._draft_id,
                      date=self.day_value.isoformat(), kind=self.kind)
        values = {key: self._value(widget) for key, widget in self.fields.items()}
        if self.kind == 'exercise':
            old_distances = self._selected_record.get('distances') or {}
            distances = {}
            for key in SPORTS:
                field = f'distance_{key}'
                value = values.pop(field)
                old = old_distances.get(key)
                distances[key] = str(old if old is not None and value == self._loaded_distances.get(key) else value)
            laps = Decimal(str(values.pop('running_laps')))
            if laps:
                distances['running'] = str(Decimal(distances['running']) + laps * 400)
            record['distances'] = distances
        elif self.kind == 'food':
            values.pop('quick_action')
            values['amount_cents'] = int(Decimal(str(values.pop('amount_yuan'))) * 100)
            values['meal_event_id'] = values['meal_event_id'] or record['id']
        return dict(record, **values)

    def save_record(self):
        record = self._record()
        if self.kind == 'food' and record['points_exempt'] and not record['exemption_reason']:
            self.warning_label.setText('免积分记录请填写豁免原因。')
            return
        try:
            self.current_id = self.store.save_record(record)
        except Exception as exc:
            self.warning_label.setText(f'保存失败：{exc}')
            return
        if self.kind == 'health':
            self._selected_record = record
            self.form_box.setTitle(f'编辑记录 #{self.current_id[:8]}')
            self.delete_button.setEnabled(True)
        else:
            self.clear_form()
        self.refresh()
        self.on_change()

    def delete_record(self):
        if self.current_id is None:
            return
        try:
            self.store.delete_record(self.current_id)
        except Exception as exc:
            self.warning_label.setText(f'删除失败：{exc}')
            return
        self.clear_form()
        self.refresh()
        self.on_change()

    def clear_form(self):
        self.current_id = None
        self._selected_record = {}
        self._loaded_distances = {}
        self._draft_id = str(uuid4())
        self.form_box.setTitle('新建记录')
        with QSignalBlocker(self.history):
            self.history.setCurrentRow(-1)
        for key, widget in self.fields.items():
            with QSignalBlocker(widget):
                self._set_value(key, widget, None)
        self.delete_button.setEnabled(False)
        self._form_changed()

    def _update_preview(self):
        self.preview_timer.stop()
        try:
            self._update_health_note()
            record = self._record()
            values = self.preview() if self._has_draft(record) else None
            state = '编辑预览' if values is not None else '当天合计'
            if values is None:
                values = self.store.day(self.day_value)
            p = values.get('points_p', values.get('closing_normal_balance'))
            h = values.get('points_h', values.get('closing_premium_balance'))
            amount = values.get('total_food_spending', values.get('amount_cents', values.get('food_spend_cents')))
            parts = [state]
            if p is not None:
                parts.append(f'普通积分 {p} P')
            if h is not None:
                parts.append(f'高级积分 {h} H')
            parts.append(f'饮食支出 {yuan(amount)} 元')
            if values.get('premium_shortfall'):
                parts.append(f'高级积分缺口 {values["premium_shortfall"]} H')
            if self.kind == 'food' and state == '编辑预览':
                for key, name, unit in (('estimated_sugar_g', '估算糖', ' g'), ('estimated_calories', '估算热量', ' kcal')):
                    if record.get(key) is not None:
                        parts.append(f'{name} {record[key]:g}{unit}')
            if self.kind == 'health' and state == '编辑预览':
                for key, name, unit in (('weight_kg', '体重', ' kg'), ('sleep_hours', '睡眠', ' h'),
                                        ('fatigue_level', '疲劳', '/10')):
                    if record.get(key) is not None:
                        parts.append(f'{name} {record[key]}{unit}')
            self.preview_label.setText(' · '.join(parts))
        except Exception as exc:
            self.preview_label.setText(f'暂无法预览：{exc}')

    def _has_draft(self, record):
        if self.current_id:
            return True
        if self.kind == 'food':
            return bool(record['food_name'] or record['amount_cents'] or record['estimated_sugar_g'] is not None
                        or record['estimated_calories'] is not None)
        if self.kind == 'exercise':
            return any(Decimal(str(distance)) > 0 for distance in record['distances'].values())
        return any(record[key] is not None for key in ('weight_kg', 'sleep_hours', 'fatigue_level')) or any(
            record[key] for key in (*SYMPTOMS, 'other_symptom', 'notes'))

    def preview(self):
        record = self._record()
        if self.kind == 'food' and not record['food_name']:
            record['food_name'] = '未命名草稿'
        return self.store.preview(record)
