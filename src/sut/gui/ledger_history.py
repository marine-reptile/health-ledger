"""Read-only calendar history for the health ledger."""
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from PySide6.QtCore import QDate, QPointF, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDateEdit, QHBoxLayout,
                               QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from .ledger_entries import MEALS, yuan

DAY = timedelta(days=1)
SPORTS = {'freestyle_swimming': '自由泳', 'breaststroke_swimming': '蛙泳', 'running': '跑步', 'cycling': '骑行'}
SYMPTOMS = {'calf_cramp': '小腿抽筋', 'ankle_pain': '踝痛', 'ankle_swelling': '踝肿'}
CATEGORIES = {'sweet_drink': '含糖饮料', 'sugar_free_drink': '无糖饮料', 'snack': '零食', 'dessert': '甜点'}
MONEY = {'total_food_spending': '全部', 'standard_meal_spending': '正餐', 'extra_food_spending': '额外'}
P = {'points_p': '余额', 'next_normal_balance': '结转'}
H = {'premium_points_earned': '获得', 'premium_points_spent': '消耗', 'premium_points_expired': '过期', 'premium_shortfall': '缺口'}


def period(day, mode):
    if mode == 'week':
        start = day - day.weekday() * DAY
        return start, start + 6 * DAY
    if mode == 'month':
        return day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])
    return day, day


def daily_rows(start, end, history, records):
    summaries = {str(r['date']): r for r in history}
    grouped = defaultdict(list)
    weights = defaultdict(list)
    for record in records:
        day = date.fromisoformat(str(record['date']))
        if record['kind'] == 'health' and record.get('weight_kg') is not None:
            weights[day].append(float(record['weight_kg']))
        if start <= day <= end:
            grouped[day].append(record)
    daily_weights = {day: sum(v) / len(v) for day, v in weights.items()}
    rows = []
    for offset in range((end - start).days + 1):
        day = start + offset * DAY
        row = dict(summaries.get(day.isoformat(), {}), date=day)
        row.setdefault('points_p', row.get('closing_normal_balance'))
        row.setdefault('premium_shortfall', row.get('premium_points_shortfall'))
        meals, servings, volume, symptoms = Counter(), Counter(), Counter(), Counter()
        sessions = defaultdict(set)
        sugar = known = unknown = 0
        fatigue = []
        for i, r in enumerate(grouped[day]):
            if r['kind'] == 'food':
                meals[r.get('meal_type')] += r.get('amount_cents') or 0
                cat = r.get('category')
                servings[cat] += r['quantity'] if r.get('quantity') is not None else 1
                if cat in ('sweet_drink', 'sugar_free_drink'):
                    if r.get('estimated_sugar_g') is None:
                        unknown += 1
                    else:
                        known += 1
                        sugar += r['estimated_sugar_g']
            elif r['kind'] == 'exercise':
                for sport, raw_amount in (r.get('distances') or {}).items():
                    if sport not in SPORTS:
                        continue
                    amount = Decimal(str(raw_amount))
                    if amount:
                        volume[sport] += amount
                        sessions[sport].add(r.get('session_id') or r.get('id') or i)
            elif r['kind'] == 'health':
                symptoms.update(k for k in SYMPTOMS if r.get(k))
                if r.get('fatigue_level') is not None:
                    fatigue.append(r['fatigue_level'])
                    if r['fatigue_level'] > 0:
                        symptoms['fatigue'] += 1
        window = [v for t, v in daily_weights.items() if day - 6 * DAY <= t <= day]
        row.update(meals=meals, servings=servings, volume=volume, sports={k: len(sessions[k]) for k in SPORTS},
                   symptoms=symptoms, fatigue=max(fatigue, default=None), sugar=sugar, known=known, unknown=unknown,
                   weight=daily_weights.get(day), average=sum(window) / len(window) if window else None)
        rows.append(row)
    return rows


class TrendChart(QWidget):
    """One independently scaled plot per unit. Missing observations break a line."""
    colors = ('#3479be', '#c56a21', '#21846a', '#9463ae')

    def set_data(self, dates, plots):
        self.dates, self.plots = dates, plots
        self.setMinimumSize(340, 160 * len(plots))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            for n, (unit, series) in enumerate(self.plots):
                height = self.height() / len(self.plots)
                self._plot(painter, n * height, height, unit, series)
        finally:
            painter.end()

    def _plot(self, painter, top, height, unit, series):
        text = self.palette().windowText().color()
        values = [float(v) for seq in series.values() for v in seq if v is not None]
        x = 8
        for index, name in enumerate(series):
            painter.setPen(QPen(QColor(self.colors[index]), 3))
            painter.drawLine(QPointF(x, top + 14), QPointF(x + 10, top + 14))
            painter.setPen(text)
            painter.drawText(QPointF(x + 14, top + 18), name)
            x += 24 + painter.fontMetrics().horizontalAdvance(name)
        if not values:
            painter.drawText(QPointF(12, top + 65), '暂无记录')
            return
        low = min(values) if unit == 'kg' else min(0, min(values))
        high = max(values) if unit == 'kg' else max(0, max(values))
        if high == low:
            high += 1
        left, right = 75, self.width() - 28
        y0, y1 = top + 38, top + height - 29
        for v, y in ((high, y0), (low, y1)):
            painter.setPen(text)
            painter.drawText(QPointF(3, y + 4), f'{v:.4g} {unit}')
            painter.setPen(self.palette().mid().color())
            painter.drawLine(QPointF(left, y), QPointF(right, y))
        count = len(self.dates)
        def xpos(j):
            return left + (right - left) * (j / (count - 1) if count > 1 else .5)
        for i, seq in enumerate(series.values()):
            painter.setPen(QPen(QColor(self.colors[i]), 2))
            previous = None
            for j, v in enumerate(seq):
                if v is None:
                    previous = None
                    continue
                point = QPointF(xpos(j), y1 - (float(v) - low) / (high - low) * (y1 - y0))
                if previous is not None:
                    painter.drawLine(previous, point)
                painter.drawEllipse(point, 2, 2)
                previous = point
        painter.setPen(text)
        for j in sorted({0, count - 1}):
            painter.drawText(QPointF(xpos(j) - 20, y1 + 18), self.dates[j].strftime('%m-%d'))


def _fmt(v):
    return '—' if v is None else f'{v:g}'


class HistoryPanel(QWidget):
    edit_day_requested = Signal(object)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        today = store.today()
        self.day_edit = QDateEdit(calendarPopup=True, displayFormat='yyyy-MM-dd', maximumDate=QDate(today))
        self.mode = QComboBox()
        for label, key in [('日', 'day'), ('周', 'week'), ('月', 'month')]:
            self.mode.addItem(label, key)
        self.range_label = QLabel()
        self.edit_button = QPushButton('编辑所选日期')
        for widget in (self.day_edit, self.mode, self.range_label, self.edit_button):
            controls.addWidget(widget)
        controls.addStretch()
        layout.addLayout(controls)
        tabs = QTabWidget()
        self.charts = []
        for name in ('每日餐费', '每日普通积分 P', '每周运动量', '高级积分 H 时间线', '体重与 7 日均值'):
            chart = TrendChart()
            tabs.addTab(chart, name)
            self.charts.append(chart)
        layout.addWidget(tabs)
        self.counts_label = QLabel()
        self.counts_label.setWordWrap(True)
        layout.addWidget(self.counts_label)
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        layout.addWidget(self.table, 1)
        self.day_edit.dateChanged.connect(lambda value: self.set_day(value.toPython()))
        self.mode.currentIndexChanged.connect(self.refresh)
        self.table.cellDoubleClicked.connect(lambda row, col: self.edit_day_requested.emit(self.rows[row]['date']))
        self.edit_button.clicked.connect(self._edit)
        self.set_day(store.today() if callable(getattr(store, 'today', None)) else date.today())

    def _edit(self):
        index = self.table.currentRow()
        self.edit_day_requested.emit(self.rows[index]['date'] if index >= 0 else self.day_value)

    def set_day(self, day: date):
        self.day_value = day
        with QSignalBlocker(self.day_edit):
            self.day_edit.setDate(day)
        self.refresh()

    def refresh(self):
        today = self.store.today()
        with QSignalBlocker(self.day_edit):
            self.day_edit.setMaximumDate(QDate(today))
            if self.day_value > today:
                self.day_value = today
            self.day_edit.setDate(QDate(self.day_value))
        start, end = period(self.day_value, self.mode.currentData())
        end = min(end, today)
        self.range_label.setText(f'{start} 至 {end}')
        records = self.store.records(date.fromordinal(max(1, start.toordinal() - 6)), end)
        self.rows = daily_rows(start, end, self.store.history(start, end), records)
        self._charts()
        self._table()
        totals = Counter()
        for row in self.rows:
            totals.update(row['sports'])
            totals.update(row['symptoms'])
        self.counts_label.setText('所选期间：' + ' · '.join(f'{name} {totals[key]} 次' for key, name in
                                            {**SPORTS, **SYMPTOMS, 'fatigue': '疲劳（>0）'}.items()))

    def _charts(self):
        dates = [row['date'] for row in self.rows]
        for chart, keys, unit in ((self.charts[0], MONEY, '元'), (self.charts[1], P, 'P'), (self.charts[3], H, 'H'),
                                  (self.charts[4], {'weight': '每日体重', 'average': '7 日均值'}, 'kg')):
            series = {label: [row.get(key) for row in self.rows] for key, label in keys.items()}
            if keys is MONEY:
                series = {label: [v / 100 if v is not None else None for v in seq] for label, seq in series.items()}
            chart.set_data(dates, [(unit, series)])
        weekly = defaultdict(Counter)
        for row in self.rows:
            weekly[row['date'] - row['date'].weekday() * DAY].update(row['volume'])
        weeks = sorted(weekly)
        groups = []
        for unit, sports in [('米', ('freestyle_swimming', 'breaststroke_swimming', 'running')), ('公里', ('cycling',))]:
            groups.append((unit, {SPORTS[s]: [weekly[w][s] for w in weeks] for s in sports}))
        self.charts[2].set_data(weeks, groups)
        self.charts[2].setToolTip('按周一分组，仅汇总所选范围内的记录')

    def _table(self):
        headers = ['日期', *(f'{v}餐费（元）' for v in MONEY.values()), *(f'{v}（元）' for v in MEALS.values()),
                   *(f'P {v}' for v in P.values()), *(f'H {v}' for v in H.values()),
                   *(f'{v}（份）' for v in CATEGORIES.values()), '已知饮料糖（g）', '已知糖记录', '未知糖记录',
                   *(f'{v}（次）' for v in SPORTS.values()), *(f'{v}（次）' for v in SYMPTOMS.values()),
                   '最高疲劳（0–10）', '体重（kg）', '7 日均重（kg）']
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            values = [row['date'].isoformat(), *(yuan(row.get(k)) for k in MONEY), *(yuan(row['meals'][k]) for k in MEALS),
                      *(_fmt(row.get(k)) for k in (*P, *H)), *(_fmt(row['servings'][k]) for k in CATEGORIES),
                      _fmt(row['sugar']) if row['known'] else '—', row['known'], row['unknown'],
                      *(row['sports'][k] for k in SPORTS), *(row['symptoms'][k] for k in SYMPTOMS),
                      _fmt(row['fatigue']), _fmt(row['weight']), '—' if row['average'] is None else f"{row['average']:.2f}"]
            for col, value in enumerate(values):
                self.table.setItem(index, col, QTableWidgetItem(str(value)))
            if row['date'] == self.day_value:
                self.table.setCurrentCell(index, 0)
        self.table.resizeColumnsToContents()
