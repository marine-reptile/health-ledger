"""Optional, loopback-only browser UI for the health ledger.

The server starts only when its owner calls ``start()``. It binds exclusively to
127.0.0.1, uses a fresh in-memory bearer token per run, and never logs requests.
A phone can reach it only through a user-managed secure SSH local forward.

The browser uses the public LedgerStore facade for replay, records and settings.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from inspect import signature
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import threading
from urllib.parse import parse_qs, urlsplit
import uuid

HOST = "127.0.0.1"
MAX_BODY_BYTES = 16 * 1024
MAX_ENTRIES = 200

MEALS = {"早餐": "breakfast", "午餐": "lunch", "晚餐": "dinner", "加餐": "extra"}
RECORD_FIELDS = {
    "food": "meal_type meal_event_id food_name category amount_cents quantity estimated_calories estimated_sugar_g points_exempt exemption_reason event_type time notes",
    "exercise": "session_id start_time end_time duration_minutes intensity distances notes",
    "health": "weight_kg sleep_hours calf_cramp ankle_pain ankle_swelling fatigue_level other_symptom notes",
}
DISTANCE_KEYS = ("freestyle_swimming", "breaststroke_swimming", "running", "cycling")
EDITABLE_RULES = frozenset("""
    breakfast_budget_cents lunch_budget_cents dinner_budget_cents points_per_yuan
    normal_meal_event_cap normal_daily_earn_cap positive_decay_rate negative_growth_rate
    normal_debt_floor weekly_debt_reset freestyle_points_per_100m breaststroke_points_per_100m
    running_points_per_lap cycling_points_per_km premium_swimming_threshold_m
    premium_running_threshold_laps premium_cycling_threshold_km premium_cap premium_valid_days
    premium_first_price_threshold_cents premium_second_price_threshold_cents streak_reward_enabled
    streak_days_required premium_first_cost premium_second_cost premium_breaststroke_threshold_m
""".split())


def _iso_date(value):
    if not isinstance(value, str):
        raise ValueError("date must be YYYY-MM-DD")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("date must be YYYY-MM-DD")
    return day


def _record(payload, today):
    kind = payload.get("kind")
    if not isinstance(kind, str) or kind not in RECORD_FIELDS:
        raise ValueError("kind must be food, exercise or health")
    allowed = set(RECORD_FIELDS[kind].split()) | {"id", "date", "kind"}
    record = {key: value for key, value in payload.items() if key in allowed}
    record["id"] = record.get("id") or str(uuid.uuid4())
    record["date"] = _iso_date(record.get("date") or today.isoformat()).isoformat()
    if kind == "food":
        meal = record.get("meal_type") or "extra"
        if not isinstance(meal, str) or MEALS.get(meal, meal) not in MEALS.values():
            raise ValueError("meal_type must be breakfast, lunch, dinner or extra")
        record["meal_type"] = MEALS.get(meal, meal)
        default_name = next(label for label, canonical in MEALS.items() if canonical == record["meal_type"])
        category = "other_extra" if record["meal_type"] == "extra" else "main_food"
        for key, default in (("meal_event_id", record["id"]), ("food_name", default_name), ("category", category)):
            value = record.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                record[key] = default
        record.setdefault("amount_cents", 0)
    return record


def _record_metrics(records):
    result = {}
    for record in records:
        metrics = result.setdefault(record["date"], {"distances": {}, "exercise_minutes": Decimal(0), "estimated_calories": Decimal(0)})
        if record["kind"] == "exercise":
            for key, value in record.get("distances", {}).items():
                if key in DISTANCE_KEYS:
                    distances = metrics["distances"]
                    distances[key] = distances.get(key, Decimal(0)) + Decimal(str(value))
            metrics["exercise_minutes"] += Decimal(str(record.get("duration_minutes") or 0))
        elif record["kind"] == "food":
            metrics["estimated_calories"] += Decimal(str(record.get("estimated_calories") or 0))
        elif record["kind"] == "health":
            metrics["weight_kg"] = record.get("weight_kg")
            metrics["sleep_hours"] = record.get("sleep_hours")
    return result


def _summary(day, metrics=None):
    return {
        "date": day["date"], "settled": day.get("settled", False),
        "P": day.get("points_p", day.get("P", day.get("closing_normal_balance"))),
        "H": day.get("points_h", day.get("H", day.get("closing_premium_balance"))),
        "food_spend_cents": day.get("total_food_spending", day.get("amount_cents")),
        "exercise_points": day.get("exercise_points_credited", day.get("normal_points_earned")),
        "distances": {}, "exercise_minutes": 0, "estimated_calories": 0,
        "weight_kg": None, "sleep_hours": None,
        **(metrics or {}),
    }


def _period_range(anchor, period):
    if period == "day":
        return anchor, anchor
    if period == "week":
        start = anchor - timedelta(days=anchor.weekday())
        return start, start + timedelta(days=6)
    if period == "month":
        return anchor.replace(day=1), anchor.replace(day=monthrange(anchor.year, anchor.month)[1])
    raise ValueError("period must be day, week or month")

_HTML = r'''<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="referrer" content="no-referrer"><title>健康账本</title>
<style>
:root{color-scheme:light;--ink:#20252b;--muted:#66717d;--line:#dfe3e8;--paper:#fff;--wash:#f5f6f7;--accent:#426b59;--danger:#a33b37}*{box-sizing:border-box}body{margin:0;background:var(--wash);color:var(--ink);font:16px/1.5 system-ui,-apple-system,"Microsoft YaHei UI","Noto Sans SC",sans-serif}header{background:#fff;border-bottom:1px solid var(--line);padding:12px max(14px,calc((100vw - 900px)/2));display:flex;gap:14px;align-items:center}h1{font-size:19px;margin:0;font-weight:650}h2{font-size:16px;margin:0 0 12px}main{max-width:900px;margin:auto;padding:14px}nav{display:flex;gap:6px;overflow:auto;border-bottom:1px solid var(--line);margin-bottom:14px}nav button{white-space:nowrap;border:0;border-bottom:2px solid transparent;background:none;padding:9px 12px;color:var(--muted);font:inherit}nav button.active{color:var(--ink);border-color:var(--accent);font-weight:600}section{display:none}section.active{display:block}.summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:10px 0}.metric,.entry,form{background:#fff;border:1px solid var(--line);padding:12px;margin:8px 0}.metric b{display:block;font-size:18px}.metric span,.meta{color:var(--muted);font-size:13px}.fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}label{display:block;color:var(--muted);font-size:13px;margin-bottom:4px}input,select,textarea{width:100%;border:1px solid #cbd1d8;border-radius:3px;padding:8px;background:#fff;color:var(--ink);font:inherit}textarea{min-height:68px;resize:vertical}.wide{grid-column:1/-1}.checkrow{display:flex;align-items:center;gap:8px}.checkrow input{width:auto}button.action{border:1px solid #b9c2cb;border-radius:3px;background:#fff;color:var(--ink);padding:7px 11px;font:inherit}button.primary{background:var(--accent);border-color:var(--accent);color:#fff}.entry-top{display:flex;justify-content:space-between;gap:12px}.entry-title{font-weight:600}.entry p{margin:6px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}.entry-actions{display:flex;gap:6px;margin-top:8px}.status{min-height:22px;color:var(--muted);margin:6px 0}.error{color:var(--danger)}@media(max-width:560px){header{padding:10px 12px}.summary{grid-template-columns:1fr 1fr}.fields{grid-template-columns:1fr}.wide{grid-column:auto}main{padding:10px}.filters{align-items:stretch}}
.history-scroll{overflow:auto}.history-table{width:100%;border-collapse:collapse;background:var(--paper)}.history-table th,.history-table td{padding:8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}.preview{background:var(--wash);padding:8px}button.action{min-height:44px}
</style></head><body>
<header><h1>健康账本</h1><span id="connection" class="meta">本机</span></header><main>
<nav id="tabs"><button class="active" data-tab="overview">总览</button><button data-tab="food">饮食</button><button data-tab="exercise">运动</button><button data-tab="health">健康</button><button data-tab="stats">历史统计</button><button data-tab="settings">设置</button></nav><div id="status" class="status" role="status"></div>
<section id="overview" class="active"><p id="ledger-day" class="meta"></p><div id="summary" class="summary"></div><div class="filters"><div><label for="from">开始日期</label><input id="from" type="date"></div><div><label for="to">结束日期</label><input id="to" type="date"></div><button id="filter" class="action">查询</button></div><div id="entries"></div></section>
<section id="food"><form data-kind="food"><input type="hidden" name="id"><h2>记录饮食</h2><div class="fields">
<div><label>日期</label><input name="date" type="date" required></div><div><label>时间（可选）</label><input name="time" type="time"></div><div><label>同餐事件 ID（可选）</label><input name="meal_event_id" maxlength="80"></div><div><label>餐次</label><select name="meal_type"><option value="extra">加餐</option><option value="breakfast">早餐</option><option value="lunch">午餐</option><option value="dinner">晚餐</option></select></div><div><label>食物</label><input name="food_name" maxlength="120" placeholder="未命名食物"></div><div><label>分类（可选）</label><input name="category" maxlength="80" placeholder="未分类"></div><div><label>金额（分）</label><input name="amount_cents" type="number" min="0" step="1" value="0" required></div><div><label>数量（可选）</label><input name="quantity" type="number" min="0.000001" step="any"></div><div><label>估算热量 kcal（可选）</label><input name="estimated_calories" type="number" min="0" step="any"></div><div><label>估算糖 g（可选）</label><input name="estimated_sugar_g" type="number" min="0" step="any"></div><div><label>事件类型（可选）</label><input name="event_type" maxlength="60"></div><div class="wide checkrow"><input name="points_exempt" type="checkbox" value="true"><label>本条不计积分</label></div><div class="wide"><label>豁免原因（可选）</label><input name="exemption_reason" maxlength="200"></div><div class="wide"><label>备注</label><textarea name="notes" maxlength="1000"></textarea></div></div><p class="preview meta" role="status">修改表单后预览当日结果。</p><p><button type="button" class="action clear-entry">清空</button> <button type="submit" class="action primary">保存饮食记录</button></p></form></section>
<section id="exercise"><form data-kind="exercise"><input type="hidden" name="id"><h2>记录运动</h2><div class="fields">
<div><label>日期</label><input name="date" type="date" required></div><div><label>场次 ID（可选）</label><input name="session_id" maxlength="80"></div><div><label>开始时间（可选）</label><input name="start_time" type="time"></div><div><label>结束时间（可选）</label><input name="end_time" type="time"></div><div><label>时长（分钟）</label><input name="duration_minutes" type="number" min="0" step="any"></div><div><label>强度（可选）</label><select name="intensity"><option value="">未填写</option><option value="1">1 轻松</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5 中等</option><option value="6">6</option><option value="7">7</option><option value="8">8</option><option value="9">9</option><option value="10">10 高强度</option></select></div><div><label>自由泳（米）</label><input name="freestyle_swimming" type="number" min="0" step="any"></div><div><label>蛙泳（米）</label><input name="breaststroke_swimming" type="number" min="0" step="any"></div><div><label>跑步（米）</label><input name="running" type="number" min="0" step="any"></div><div><label>骑行（公里）</label><input name="cycling" type="number" min="0" step="any"></div><div class="wide"><label>备注</label><textarea name="notes" maxlength="1000"></textarea></div></div><p class="preview meta" role="status">修改表单后预览当日结果。</p><p><button type="button" class="action clear-entry">清空</button> <button type="submit" class="action primary">保存运动记录</button></p></form></section>
<section id="health"><form data-kind="health"><input type="hidden" name="id"><h2>记录健康</h2><div class="fields">
<div><label>日期</label><input name="date" type="date" required></div><div><label>体重（kg，可选）</label><input name="weight_kg" type="number" min="1" max="500" step="any"></div><div><label>睡眠（小时，可选）</label><input name="sleep_hours" type="number" min="0" max="24" step="any"></div><div><label>疲劳程度（0–10，可选）</label><input name="fatigue_level" type="number" min="0" max="10" step="1"></div><div class="checkrow"><input name="calf_cramp" type="checkbox" value="true"><label>小腿抽筋</label></div><div class="checkrow"><input name="ankle_pain" type="checkbox" value="true"><label>踝关节疼痛</label></div><div class="checkrow"><input name="ankle_swelling" type="checkbox" value="true"><label>踝关节肿胀</label></div><div class="wide"><label>其他症状（可选）</label><input name="other_symptom" maxlength="200"></div><div class="wide"><label>备注</label><textarea name="notes" maxlength="1000"></textarea></div></div><p class="preview meta" role="status">修改表单后预览当日结果。</p><p><button type="button" class="action clear-entry">清空</button> <button type="submit" class="action primary">保存健康记录</button></p></form></section>
<section id="stats">
  <form id="history-form"><h2>历史统计</h2><div class="fields">
    <label>日期<input id="history-date" type="date" required></label>
    <label>周期<select id="history-period"><option value="day">日</option><option value="week">周</option><option value="month">月</option></select></label>
  </div><p><button class="action">查询统计</button></p></form>
  <p id="history-range" class="meta" role="status"></p>
  <div class="history-scroll" tabindex="0" aria-label="每日统计">
    <table class="history-table"><thead><tr><th>日期</th><th>P</th><th>H</th><th>运动</th><th>体重</th></tr></thead><tbody id="history-days"></tbody></table>
  </div>
</section>
<section id="settings">
  <form id="rules-form"><h2>积分规则</h2><div class="fields">
    <label>生效日期<input id="rules-date" type="date" required></label>
    <p id="rule-version" class="meta" role="status"></p>
  </div><p class="meta">规则按生效日期应用。保存相同日期会替换该版本。</p>
  <div id="rule-fields" class="fields"></div>
  <p><button id="rules-save" class="action primary" disabled>保存规则</button></p></form>
  <div class="entry"><h2>导出账本</h2><button id="export" type="button" class="action">下载 JSON</button></div>
</section>
</main><script>
(() => {
  const token = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
  const $ = selector => document.querySelector(selector);
  const forms = [...document.querySelectorAll("form[data-kind]")];
  const labels = {food:"饮食", exercise:"运动", health:"健康"};
  const meals = {breakfast:"早餐", lunch:"午餐", dinner:"晚餐", extra:"加餐"};
  const distances = {freestyle_swimming:["自由泳","m"], breaststroke_swimming:["蛙泳","m"], running:["跑步","m"], cycling:["骑行","km"]};
  const money = cents => cents == null ? "—" : (Number(cents) / 100).toFixed(2) + " 元";
  const unit = (value, label) => value == null ? "—" : `${value} ${label}`;
  let today, tab = "overview", ruleRequest = 0, historyRequest = 0;

  function notice(message, error = false) {
    $("#status").textContent = message;
    $("#status").classList.toggle("error", error);
  }
  async function response(path, options = {}) {
    const headers = {Authorization: "Bearer " + token};
    if (options.body) headers["Content-Type"] = "application/json";
    const resp = await fetch(path, {...options, headers, cache:"no-store", credentials:"omit"});
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      throw new Error(data.error || ("HTTP " + resp.status));
    }
    return resp;
  }
  async function api(path, options) { return (await response(path, options)).json(); }
  function post(path, body, signal) { return api(path, {method:"POST", body:JSON.stringify(body), signal}); }
  function el(tag, value, cls) {
    const node = document.createElement(tag);
    node.textContent = String(value ?? "");
    if (cls) node.className = cls;
    return node;
  }
  function exerciseText(day) {
    const parts = [];
    for (const [key, [sport, lengthUnit]] of Object.entries(distances)) {
      const value = (day.distances || {})[key];
      if (Number(value) > 0) parts.push(`${sport} ${unit(value, lengthUnit)}`);
    }
    if (Number(day.exercise_minutes) > 0) parts.push(unit(day.exercise_minutes, "分钟"));
    if (Number(day.exercise_points) > 0) parts.push(unit(day.exercise_points, "P"));
    return parts.join(" · ") || "—";
  }
  function renderSummary(day) {
    $("#ledger-day").textContent = `${day.date} · ${day.settled ? "已结算" : "待结算"}`;
    const values = [["P 积分", day.P], ["H 积分", day.H], ["饮食金额", money(day.food_spend_cents)],
      ["运动", exerciseText(day)], ["估算热量", unit(day.estimated_calories, "kcal")],
      ["睡眠", unit(day.sleep_hours, "小时")], ["体重", unit(day.weight_kg, "kg")]];
    $("#summary").replaceChildren(...values.map(([label, value]) => {
      const metric = el("div", "", "metric");
      metric.append(el("span", label), el("b", value ?? "—"));
      return metric;
    }));
  }
  function detail(entry) {
    const items = entry.kind === "food" ? [meals[entry.meal_type], entry.category, money(entry.amount_cents),
      entry.quantity != null && unit(entry.quantity, "份"), entry.estimated_calories != null && unit(entry.estimated_calories, "kcal"),
      entry.estimated_sugar_g != null && unit(entry.estimated_sugar_g, "g 糖")]
      : entry.kind === "exercise" ? [exerciseText({...entry, exercise_minutes:entry.duration_minutes}), entry.intensity && `强度 ${entry.intensity}`]
      : [entry.weight_kg != null && unit(entry.weight_kg, "kg"), entry.sleep_hours != null && unit(entry.sleep_hours, "小时睡眠"),
         entry.fatigue_level != null && `疲劳 ${entry.fatigue_level}/10`, entry.calf_cramp && "小腿抽筋", entry.ankle_pain && "踝痛",
         entry.ankle_swelling && "踝肿", entry.other_symptom];
    return items.filter(Boolean).join(" · ");
  }
  function renderEntries(entries) {
    $("#entries").replaceChildren(...entries.slice().reverse().map(entry => {
      const card = el("article", "", "entry");
      const top = el("div", "", "entry-top");
      top.append(el("span", entry.food_name || labels[entry.kind], "entry-title"),
                 el("span", [entry.date, entry.time || entry.start_time].filter(Boolean).join(" "), "meta"));
      card.append(top, el("div", detail(entry), "meta"));
      if (entry.notes) card.append(el("p", entry.notes));
      const actions = el("div", "", "entry-actions");
      const edit = el("button", "编辑", "action");
      edit.onclick = () => editEntry(entry);
      const remove = el("button", "删除", "action");
      remove.onclick = async () => {
        if (!confirm("删除这条记录？")) return;
        try {
          await api("/api/entries?id=" + encodeURIComponent(entry.id), {method:"DELETE"});
          await refresh();
        } catch (error) { notice(error.message, true); }
      };
      actions.append(edit, remove);
      card.append(actions);
      return card;
    }));
  }
  let stateRequest = 0;
  async function refresh() {
    const request = ++stateRequest;
    try {
      const data = await api("/api/state");
      if (request !== stateRequest) return;
      const previous = today;
      today = data.today;
      for (const form of forms) {
        const field = form.elements.namedItem("date");
        if (!field.value || (field.value === previous && !form.dataset.changed && !form.elements.namedItem("id").value)) field.value = today;
      }
      $("#history-date").max = today;
      $("#rules-date").min = today;
      if (!previous) {
        $("#from").value = data.start;
        $("#history-date").value = today;
        $("#rules-date").value = today;
      }
      if (!previous || $("#to").value === previous) $("#to").value = today;
      renderSummary(data.summary);
      $("#connection").textContent = data.profile.timezone || "本机账本";
      const start = $("#from").value || data.start, end = $("#to").value || today;
      const entries = start === data.start && end === today ? data.entries :
        (await api("/api/entries?" + new URLSearchParams({start, end}))).entries;
      if (request === stateRequest) renderEntries(entries);
    } catch (error) { if (request === stateRequest) notice(error.message, true); }
  }

  function formRecord(form) {
    const record = {kind:form.dataset.kind};
    if (record.kind === "exercise") record.distances = {};
    for (const [key, value] of new FormData(form)) {
      if (value === "") continue;
      const {type} = form.elements.namedItem(key);
      if (Object.hasOwn(distances, key)) record.distances[key] = value;
      else record[key] = type === "checkbox" ? true : ["amount_cents", "fatigue_level"].includes(key) ? Number(value) : value;
    }
    return record;
  }
  const pendingPreviews = new WeakMap();
  function clearPreview(form) {
    const pending = pendingPreviews.get(form);
    if (!pending) return;
    clearTimeout(pending.timer);
    pending.abort.abort();
    pendingPreviews.delete(form);
  }
  function preview(form) {
    clearPreview(form);
    const output = form.querySelector(".preview");
    if (!token || !form.checkValidity()) {
      output.textContent = "请检查输入后再预览。";
      return;
    }
    output.textContent = "正在计算预览…";
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const {result} = await post("/api/preview", formRecord(form), abort.signal);
        if (!abort.signal.aborted) output.textContent = `${result.date} 预计 P ${result.P} / H ${result.H} · 饮食 ${money(result.food_spend_cents)} · 运动 ${exerciseText(result)} · 体重 ${unit(result.weight_kg, "kg")}`;
      } catch (error) { if (!abort.signal.aborted) output.textContent = error.message; }
    }, 300);
    pendingPreviews.set(form, {timer, abort});
  }
  function resetForm(form) {
    clearPreview(form);
    form.reset();
    delete form.dataset.changed;
    form.elements.namedItem("date").value = today || "";
    form.querySelector("button[type=submit]").textContent = `保存${labels[form.dataset.kind]}记录`;
    form.querySelector(".preview").textContent = "修改表单后预览当日结果。";
  }
  function editEntry(entry) {
    const form = forms.find(item => item.dataset.kind === entry.kind);
    if (!form) return;
    resetForm(form);
    for (const [key, value] of Object.entries({...entry, ...entry.distances})) {
      const field = form.elements.namedItem(key);
      if (!field || value == null || typeof value === "object") continue;
      if (field.type === "checkbox") field.checked = value === true;
      else {
        if (field.type === "select-one" && ![...field.options].some(option => option.value === String(value))) field.add(new Option(value, value));
        field.value = value;
      }
    }
    form.querySelector("button[type=submit]").textContent = "更新记录";
    selectTab(entry.kind);
    preview(form);
  }
  for (const form of forms) {
    form.querySelector(".clear-entry").onclick = () => resetForm(form);
    form.oninput = () => { form.dataset.changed = "true"; preview(form); };
    form.onsubmit = async event => {
      event.preventDefault();
      clearPreview(form);
      const submit = form.querySelector("button[type=submit]");
      submit.disabled = true;
      try {
        await post("/api/entries", formRecord(form));
        resetForm(form);
        selectTab("overview");
        notice("已保存");
        await refresh();
      } catch (error) { notice(error.message, true); }
      finally { submit.disabled = false; }
    };
  }

  async function loadHistory() {
    const request = ++historyRequest;
    const output = $("#history-range");
    $("#history-days").replaceChildren();
    output.textContent = "正在查询…";
    try {
      const data = await api("/api/history?" + new URLSearchParams({date:$("#history-date").value, period:$("#history-period").value}));
      if (request !== historyRequest) return;
      output.textContent = `${data.start} 至 ${data.end}`;
      $("#history-days").replaceChildren(...data.days.map(day => {
        const row = document.createElement("tr");
        const dayCell = el("th", day.date);
        dayCell.scope = "row";
        row.append(dayCell, ...[day.P, day.H, exerciseText(day), unit(day.weight_kg, "kg")].map(value => el("td", value ?? "—")));
        return row;
      }));
    } catch (error) { if (request === historyRequest) output.textContent = error.message; }
  }
  $("#history-form").onsubmit = event => { event.preventDefault(); loadHistory(); };

  const ruleLabels = {
    breakfast_budget_cents:"早餐预算（分）", lunch_budget_cents:"午餐预算（分）", dinner_budget_cents:"晚餐预算（分）",
    points_per_yuan:"每元消耗 P", normal_meal_event_cap:"单餐 P 消耗上限", normal_daily_earn_cap:"日运动 P 上限",
    positive_decay_rate:"正余额结转系数", negative_growth_rate:"负余额结转系数", normal_debt_floor:"P 余额下限",
    weekly_debt_reset:"每周清除欠账", freestyle_points_per_100m:"自由泳每百米 P", breaststroke_points_per_100m:"蛙泳每百米 P",
    running_points_per_lap:"跑步每圈 P", cycling_points_per_km:"骑行每公里 P", premium_swimming_threshold_m:"游泳奖励门槛（米）",
    premium_running_threshold_laps:"跑步奖励门槛（圈）", premium_cycling_threshold_km:"骑行奖励门槛（公里）",
    premium_cap:"H 余额上限", premium_valid_days:"H 有效天数", premium_first_price_threshold_cents:"第一档餐费门槛（分）",
    premium_second_price_threshold_cents:"第二档餐费门槛（分）", streak_reward_enabled:"连续记录奖励",
    streak_days_required:"奖励所需连续天数", premium_first_cost:"第一档消耗 H", premium_second_cost:"第二档消耗 H",
    premium_breaststroke_threshold_m:"蛙泳奖励门槛（米）",
  };
  async function loadRules() {
    const request = ++ruleRequest;
    const output = $("#rule-version"), dateInput = $("#rules-date"), container = $("#rule-fields");
    $("#rules-save").disabled = true;
    container.replaceChildren();
    if (!dateInput.checkValidity()) { output.textContent = "请选择有效的生效日期。"; return; }
    const effective = dateInput.value;
    output.textContent = "正在查询…";
    try {
      const data = await api("/api/rules?" + new URLSearchParams({date:effective}));
      if (request !== ruleRequest) return;
      const version = data.versions.filter(item => item.effective_date <= effective).at(-1);
      output.textContent = version ? `版本 ${version.version} · ${version.effective_date}` : "当前有效规则";
      for (const [key, label] of Object.entries(ruleLabels)) {
        if (!data.editable.includes(key) || !Object.hasOwn(data.rules, key)) continue;
        const input = document.createElement("input"), value = data.rules[key];
        input.name = key;
        if (typeof value === "boolean") {
          input.type = "checkbox";
          input.defaultChecked = value;
        } else {
          input.type = "number";
          input.step = "any";
          input.required = true;
          input.defaultValue = value;
        }
        const wrapper = el("label", label, input.type === "checkbox" ? "checkrow" : "");
        wrapper.append(input);
        container.append(wrapper);
      }
      $("#rules-save").disabled = !container.children.length;
    } catch (error) { if (request === ruleRequest) output.textContent = error.message; }
  }
  $("#rules-date").onchange = loadRules;
  $("#rules-form").onsubmit = async event => {
    event.preventDefault();
    const rules = {};
    for (const field of $("#rule-fields").querySelectorAll("input")) {
      if (field.type === "checkbox" && field.checked !== field.defaultChecked) rules[field.name] = field.checked;
      else if (field.type === "number" && field.value !== field.defaultValue) rules[field.name] = field.value;
    }
    if (!Object.keys(rules).length) { notice("规则未更改"); return; }
    const submit = $("#rules-save");
    submit.disabled = true;
    try {
      await post("/api/rules", {date:$("#rules-date").value, rules});
      notice("规则已保存");
      await loadRules();
    } catch (error) { submit.disabled = false; notice(error.message, true); }
  };
  $("#export").onclick = async () => {
    try {
      const url = URL.createObjectURL(await (await response("/api/export")).blob());
      const link = el("a");
      link.href = url;
      link.download = "health-ledger.json";
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (error) { notice(error.message, true); }
  };
  function selectTab(nextTab) {
    tab = nextTab;
    notice("");
    document.querySelectorAll("#tabs button").forEach(button => button.classList.toggle("active", button.dataset.tab === tab));
    document.querySelectorAll("main section").forEach(section => section.classList.toggle("active", section.id === tab));
    if (today && tab === "stats") loadHistory();
    if (today && tab === "settings") loadRules();
  }
  $("#tabs").onclick = event => { if (event.target.dataset.tab) selectTab(event.target.dataset.tab); };
  $("#filter").onclick = () => { notice(""); refresh(); };
  if (!token) notice("缺少本次会话访问令牌。请从工作站重新打开浏览器账本。", true);
  else refresh().then(() => { if (today && tab !== "overview") selectTab(tab); });
})();
</script></body></html>'''


class LedgerWeb:
    """Ephemeral browser access to an existing ledger store, bound only to loopback."""

    def __init__(self, store, *, port: int = 0, bind_host: str = HOST):
        if bind_host != HOST:
            raise ValueError("Ledger browser may only bind to 127.0.0.1")
        self.store = store
        self.token = secrets.token_urlsafe(32)
        self._server = None
        self._thread = None
        self._requested_port = int(port)

    @property
    def running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    @property
    def port(self) -> int | None:
        return self._server.server_address[1] if self._server else None

    @property
    def url(self) -> str | None:
        return f"http://127.0.0.1:{self.port}/#{self.token}" if self.port else None

    def start(self) -> str:
        if self.running:
            return self.url
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "HealthLedger"
            sys_version = ""

            def log_message(self, _format, *args):
                # Do not log request lines, headers, payloads, IPs, or private ledger data.
                return

            def _send(self, status: int, body: bytes, content_type: str, *, attachment=None):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Pragma", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
                self.send_header("Connection", "close")
                if attachment:
                    self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def _loopback_host(self) -> bool:
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return False
                hosts = self.headers.get_all("Host", [])
                if len(hosts) != 1:
                    return False
                hostname, sep, port = hosts[0].lower().partition(":")
                return hostname in ("127.0.0.1", "localhost") and (
                    not sep or (port.isascii() and port.isdecimal() and len(port) <= 5 and 0 < int(port) <= 65535)
                )

            def _authorized(self, mutation: bool = False) -> bool:
                if not self._loopback_host():
                    return False
                # A local forward can expose a different loopback port on the phone.
                if mutation:
                    origins = self.headers.get_all("Origin", [])
                    if origins and (len(origins) != 1 or origins[0].lower() != "http://" + self.headers["Host"].lower()):
                        return False
                auth = self.headers.get("Authorization", "")
                return secrets.compare_digest(auth.encode("latin-1"), f"Bearer {owner.token}".encode("ascii"))

            def _json_body(self) -> dict:
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    raise ValueError("Content-Type must be application/json")
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > MAX_BODY_BYTES:
                    raise ValueError("Request body size is invalid")
                data = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
                return data

            def _json(self, status, data, **options):
                body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
                self._send(status, body, "application/json; charset=utf-8", **options)

            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path == "/":
                    if self._loopback_host():
                        self._send(200, _HTML.encode("utf-8"), "text/html; charset=utf-8")
                    else:
                        self._send(403, b"forbidden", "text/plain; charset=utf-8")
                    return
                if not self._authorized():
                    self._json(403, {"error": "forbidden"})
                    return
                store = owner.store
                try:
                    path = parsed.path
                    params = parse_qs(parsed.query, keep_blank_values=True)
                    today = store.today()
                    recent = date.fromordinal(max(1, today.toordinal() - 29))
                    if path == "/api/state":
                        entries = store.records(recent, today)
                        today_iso = today.isoformat()
                        metrics = _record_metrics(r for r in entries if r["date"] == today_iso)
                        day = store.day(today)
                        self._json(200, {"today": today_iso, "start": recent, "day": day,
                                         "summary": _summary(day, metrics.get(today_iso)), "entries": entries[-MAX_ENTRIES:],
                                         "profile": store.profile(), "rules": store.rules(today)})
                    elif path == "/api/entries":
                        start = _iso_date(params.get("start", [recent.isoformat()])[0])
                        end = _iso_date(params.get("end", [today.isoformat()])[0])
                        if start > end:
                            raise ValueError("start must not follow end")
                        self._json(200, {"entries": store.records(start, end)[-MAX_ENTRIES:]})
                    elif path == "/api/history":
                        anchor = _iso_date(params.get("date", [today.isoformat()])[0])
                        period = params.get("period", ["day"])[0]
                        if anchor > today:
                            raise ValueError("history date must not be in the future")
                        start, end = _period_range(anchor, period)
                        end = min(end, today)
                        metrics = _record_metrics(store.records(start, end))
                        daily = [_summary(row, metrics.get(row["date"])) for row in store.history(start, end)]
                        self._json(200, {"start": start, "end": end, "days": daily})
                    elif path == "/api/rules":
                        effective = _iso_date(params.get("date", [today.isoformat()])[0])
                        versions = getattr(store, "rule_versions", None)
                        self._json(200, {"rules": store.rules(effective), "versions": versions() if versions else [],
                                         "editable": sorted(EDITABLE_RULES)})
                    elif path == "/api/export":
                        export_payload = getattr(store, "export_payload", None)
                        if export_payload:
                            payload = export_payload()
                        else:
                            with TemporaryDirectory(prefix="health-ledger-export-") as directory:
                                destination = Path(directory) / "ledger.json"
                                store.export_json(destination)
                                payload = json.loads(destination.read_text(encoding="utf-8"))
                        self._json(200, payload, attachment="health-ledger.json")
                    else:
                        self._json(404, {"error": "not found"})
                except (ValueError, OverflowError):
                    self._json(400, {"error": "invalid date, period or range"})
                except (ConnectionResetError, BrokenPipeError):
                    self.close_connection = True
                except Exception:
                    self._json(500, {"error": "ledger read failed"})

            def do_POST(self):
                if not self._authorized(mutation=True):
                    self._json(403, {"error": "forbidden"})
                    return
                store = owner.store
                try:
                    payload = self._json_body()
                    if self.path in ("/api/entries", "/api/preview"):
                        record = _record(payload, store.today())
                        if self.path == "/api/entries":
                            result = store.save_record(record)
                        else:
                            day = _iso_date(record["date"])
                            records = [r for r in store.records(day, day) if r["id"] != record["id"]]
                            if record["kind"] == "health" and any(r["kind"] == "health" for r in records):
                                raise ValueError("health logs allow only one record per day")
                            result = _summary(store.preview(record), _record_metrics([*records, record])[record["date"]])
                    elif self.path == "/api/settle":
                        result = store.settle(_iso_date(payload.get("date")))
                    elif self.path == "/api/rules":
                        effective = _iso_date(payload.get("date"))
                        if effective < store.today():
                            raise ValueError("rule changes cannot be backdated in the browser")
                        current = store.rules(effective)
                        patch = payload.get("rules")
                        if not isinstance(patch, dict) or not patch or set(patch) - (EDITABLE_RULES & current.keys()):
                            raise ValueError("rules must contain only supported settings")
                        result = store.save_rules(effective, {**current, **patch})
                    else:
                        self._json(404, {"error": "not found"})
                        return
                    self._json(200, {"ok": True, "result": result})
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                except (ConnectionResetError, BrokenPipeError):
                    self.close_connection = True
                except Exception:
                    self._json(500, {"error": "ledger update failed"})


            def do_DELETE(self):
                if not self._authorized(mutation=True):
                    self._send(403, b'{"error":"forbidden"}', "application/json; charset=utf-8")
                    return
                try:
                    parsed = urlsplit(self.path)
                    if parsed.path != "/api/entries":
                        self._send(404, b'{"error":"not found"}', "application/json; charset=utf-8")
                        return
                    entry_id = parse_qs(parsed.query).get("id", [""])[0].strip()
                    if not entry_id:
                        raise ValueError("id is required")
                    result = owner.store.delete_record(entry_id)
                    body = json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str).encode("utf-8")
                    self._send(200, body, "application/json; charset=utf-8")
                except ValueError as exc:
                    self._send(400, json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                except Exception:
                    self._send(500, b'{"error":"ledger delete failed"}', "application/json; charset=utf-8")

        self._server = ThreadingHTTPServer((HOST, self._requested_port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="health-ledger-web", daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)
        # Invalidate the browser credential immediately, including any still-open tabs.
        self.token = secrets.token_urlsafe(32)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False
