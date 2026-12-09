"""Qt editors of raw ledger records and store-backed previews."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDoubleSpinBox, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSpinBox, QToolButton, QVBoxLayout, QWidget,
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
        self.preview_label.setHidden(self.kind == 'health')

        self.form_box = QGroupBox('快速记录')
        form_layout = QVBoxLayout(self.form_box)
        self.form = QFormLayout()
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.addLayout(self.form)
        self.details_button = QToolButton(text='更多选项', checkable=True)
        self.details_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.details_button.setArrowType(Qt.ArrowType.RightArrow)
        form_layout.addWidget(self.details_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.details_box = QWidget()
        self.details_form = QFormLayout(self.details_box)
        self.details_form.setContentsMargins(0, 0, 0, 0)
        self.details_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.details_box.hide()
        self.details_button.toggled.connect(self._toggle_details)
        form_layout.addWidget(self.details_box)
        self.fields = {}
        self._build_fields()
        root.addWidget(self.form_box)
        root.addWidget(self.preview_label)
        self.warning_label = label('')
        root.addWidget(self.warning_label)
        self.health_note = label('')
        root.addWidget(self.health_note)
        self.health_note.hide()

        actions = QHBoxLayout()
        self.save_button = QPushButton('保存', clicked=self.save_record)
        self.save_button.setProperty('primary', True)
        self.delete_button = QPushButton('删除当前', clicked=self.delete_record)
        clear = (lambda: self.set_day(self.day_value)) if self.kind == 'health' else self.clear_form
        self.clear_button = QPushButton('清空', clicked=clear)
        for widget in (self.save_button, self.delete_button, self.clear_button):
            actions.addWidget(widget)
        actions.addStretch(1)
        root.addLayout(actions)

        self.history = QListWidget(alternatingRowColors=True)
        self.history.currentItemChanged.connect(self._select_item)
        self.history.setMinimumHeight(90)
        self.history_label = QLabel('当天记录')
        root.addWidget(self.history_label)
        root.addWidget(self.history, 1)
        root.addStretch()

    def _toggle_details(self, expanded):
        self.details_box.setVisible(expanded)
        self.details_button.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)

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

    def _add(self, key, name, widget, *, detail=False):
        layout = self.details_form if detail else self.form
        layout.addRow(name, self._track(key, widget))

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
            self._add('meal_type', '餐次', self._combo({'extra': MEALS['extra'], **MEALS}))
            amount = self._number(2, minimum=-0.01, optional=True)
            amount.setSingleStep(0.01)
            self._add('amount_yuan', '金额（元）', amount)
            self._add('food_name', '食物名称', QLineEdit(placeholderText='留空时使用餐次名称'), detail=True)
            self._add('category', '类别', self._combo({'': '按餐次归类', **FOOD_CATEGORIES}), detail=True)
            event_row = QHBoxLayout()
            event = QComboBox(editable=True, insertPolicy=QComboBox.InsertPolicy.NoInsert)
            event.lineEdit().setPlaceholderText('留空创建独立餐次，或选择当天已有餐次')
            self._track('meal_event_id', event)
            event.lineEdit().textChanged.connect(self._form_changed)
            event_row.addWidget(event, 1)
            self.new_event_button = QPushButton('新餐次', clicked=event.clearEditText)
            event_row.addWidget(self.new_event_button)
            self.details_form.addRow('合并到同一餐', event_row)
            self._add('quantity', '数量', self._number(6, minimum=0.000001), detail=True)
            self._add('estimated_sugar_g', '估算糖（g）', self._number(1, minimum=-0.1, optional=True), detail=True)
            self._add('estimated_calories', '估算热量（kcal）', self._number(1, minimum=-0.1, optional=True), detail=True)
            self._add('points_exempt', '免积分', QCheckBox(), detail=True)
            self._add('exemption_reason', '豁免原因', QLineEdit(), detail=True)
            self._add('event_type', '事件类型', self._combo(EVENT_TYPES), detail=True)
            self._add('time', '时间（HH:mm）', QLineEdit(), detail=True)
        elif self.kind == 'exercise':
            self._add('sport', '运动项目', self._combo({
                key: SPORTS[key][0] for key in ('running', 'cycling', 'freestyle_swimming', 'breaststroke_swimming')
            }))
            for key, (name, unit, places) in SPORTS.items():
                self._add(f'distance_{key}', f'{name}（{unit}）', self._number(places))
            self._add('running_laps', '另计跑道圈数（每圈 400 米）', self._number(1), detail=True)
            self._add('start_time', '开始（HH:mm）', QLineEdit(), detail=True)
            self._add('end_time', '结束（HH:mm）', QLineEdit(), detail=True)
            self._add('intensity', '强度', self._combo({'': '未填写', '低': '低', '中': '中', '高': '高'}), detail=True)
            self._add('duration_minutes', '时长（分钟）', QSpinBox(maximum=1440), detail=True)
        else:
            self._add('weight_kg', '体重（kg）', self._number(1, maximum=500, optional=True))
            self._add('sleep_hours', '睡眠（小时）', self._number(1, minimum=-0.1, maximum=24, optional=True))
            for key, name in SYMPTOMS.items():
                self._add(key, name, QCheckBox(), detail=True)
            fatigue = QSpinBox(minimum=-1, maximum=10, specialValueText='未填写')
            self._add('fatigue_level', '疲劳等级（0–10）', fatigue, detail=True)
            self._add('other_symptom', '其他症状', QLineEdit(), detail=True)
        self._add('notes', '备注', QLineEdit(), detail=True)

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
        if self.kind == 'exercise':
            self._update_health_note()
        self._update_preview()

    def _refresh_list(self):
        show_history = self.kind != 'health' and bool(self.current_records)
        self.history_label.setVisible(show_history)
        self.history.setVisible(show_history)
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
            meal = MEALS.get(record.get('meal_type'), '餐次')
            title = record.get('food_name')
            name = f'{meal} · {title}' if title and title != meal else meal
            return f"{name} · {yuan(record.get('amount_cents'))} 元"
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
        self.form_box.setTitle('编辑记录')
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
            sport = self.fields['sport']
            with QSignalBlocker(sport):
                for key in SPORTS:
                    if Decimal(str(distances.get(key, 0))) > 0:
                        sport.setCurrentIndex(sport.findData(key))
                        break
        self._loaded_values = {key: self._value(widget) for key, widget in self.fields.items()}
        self.delete_button.show()
        self.clear_button.setText('还原' if self.kind == 'health' else '新建')
        self.clear_button.show()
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

    def _form_changed(self, *changes):
        self._show_message('')
        if changes:
            self.clear_button.show()
        if self.kind == 'health':
            self._update_health_note()
        else:
            if self.kind == 'food':
                self.details_form.setRowVisible(self.fields['exemption_reason'], self.fields['points_exempt'].isChecked())
            else:
                sport = self.fields['sport'].currentData()
                for key in SPORTS:
                    field = self.fields[f'distance_{key}']
                    self.form.setRowVisible(field, key == sport or field.value() > 0)
            self.preview_timer.start()

    def _show_message(self, message):
        self.warning_label.setText(message)
        self.warning_label.setVisible(bool(message))

    def _update_health_note(self):
        if self.kind == 'food':
            return
        guidance = ''
        if self.kind == 'exercise':
            records = self.store.records(self.day_value, self.day_value)
            if any(record['kind'] == 'health' and any(record.get(key) for key in SYMPTOMS) for record in records):
                guidance = '当天记录了身体不适。' + HEALTH_GUIDANCE
        elif any(self.fields[key].isChecked() for key in SYMPTOMS):
            guidance = '已勾选身体不适。' + HEALTH_GUIDANCE
        self.health_note.setText(guidance)
        self.health_note.setVisible(bool(guidance))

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
        for key in values.keys() & self._selected_record.keys():
            if values[key] == self._loaded_values.get(key):
                values[key] = self._selected_record[key]
        if self.kind == 'exercise':
            del values['sport']
            old_distances = self._selected_record.get('distances') or {}
            distances = {}
            for key in SPORTS:
                field = f'distance_{key}'
                value = values.pop(field)
                old = old_distances.get(key)
                distances[key] = str(old if old is not None and value == self._loaded_values.get(field) else value)
            laps = Decimal(str(values.pop('running_laps')))
            if laps:
                distances['running'] = str(Decimal(distances['running']) + laps * 400)
            record['distances'] = distances
        elif self.kind == 'food':
            amount = values.pop('amount_yuan')
            cents = int(Decimal(str(amount or 0)) * 100)
            values['amount_cents'] = record.get('amount_cents', cents) if amount == self._loaded_values.get('amount_yuan') else cents
            values['meal_event_id'] = values['meal_event_id'] or record['id']
            values['category'] = values['category'] or ('other_extra' if values['meal_type'] == 'extra' else 'main_food')
        return dict(record, **values)

    def save_record(self):
        record = self._record()
        if not self._has_draft(record):
            self._show_message({'food': '请先填写金额或食物名称。', 'exercise': '请填写运动距离。',
                                'health': '请填写至少一项健康记录。'}[self.kind])
            return
        if self.kind == 'food' and record['points_exempt'] and not record['exemption_reason']:
            self.details_button.setChecked(True)
            self._show_message('免积分记录请填写豁免原因。')
            return
        try:
            if self.kind == 'food' and not record['food_name']:
                record['food_name'] = MEALS[record['meal_type']]
            self.current_id = self.store.save_record(record)
        except Exception as exc:
            self._show_message(f'保存失败：{exc}')
            return
        if self.kind != 'health':
            self.clear_form()
        self.refresh()
        if self.kind == 'health':
            self._select_item(self.history.currentItem())
        self._show_message('已保存')
        self.on_change()

    def delete_record(self):
        if self.current_id is None:
            return
        try:
            self.store.delete_record(self.current_id)
        except Exception as exc:
            self._show_message(f'删除失败：{exc}')
            return
        self.clear_form()
        self.refresh()
        self.on_change()

    def clear_form(self):
        self.current_id = None
        self._selected_record = {}
        self._loaded_values = {}
        self._draft_id = str(uuid4())
        self.form_box.setTitle('快速记录')
        self.details_button.setChecked(False)
        with QSignalBlocker(self.history):
            self.history.setCurrentRow(-1)
        for key, widget in self.fields.items():
            with QSignalBlocker(widget):
                self._set_value(key, widget, None)
        self.delete_button.hide()
        self.clear_button.setText('清空')
        self.clear_button.hide()
        self._form_changed()

    def _update_preview(self):
        if self.kind == 'health':
            return
        self.preview_timer.stop()
        try:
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
            self.preview_label.setText(' · '.join(parts))
        except Exception as exc:
            self.preview_label.setText(f'暂无法预览：{exc}')

    def _has_draft(self, record):
        if self.current_id:
            return True
        if self.kind == 'food':
            return bool(record['food_name'] or self._value(self.fields['amount_yuan']) is not None or record['estimated_sugar_g'] is not None
                        or record['estimated_calories'] is not None)
        if self.kind == 'exercise':
            return any(Decimal(str(distance)) > 0 for distance in record['distances'].values())
        return any(record[key] is not None for key in ('weight_kg', 'sleep_hours', 'fatigue_level')) or any(
            record[key] for key in (*SYMPTOMS, 'other_symptom', 'notes'))

    def preview(self):
        record = self._record()
        if self.kind == 'food' and not record['food_name']:
            record['food_name'] = MEALS[record['meal_type']]
        return self.store.preview(record)
