from flask import Flask, render_template_string, jsonify, request
import serial
import serial.tools.list_ports
import threading
import re
import time
import json
import os
from datetime import datetime, date

app = Flask(__name__)

# 🔌 CONFIGURATION
DEFAULT_PORT = 'COM05'
BAUD_RATE = 9600
LOG_FILE = os.path.join(os.path.dirname(__file__), 'energy_log.json')

# 💰 Indian Electricity Tariff Slabs (₹/unit) - Domestic
# First 100 units are FREE. Charges apply only above 100.
TARIFF_SLABS = [
    (100, 0.00),   # 0–100 units → FREE
    (200, 5.00),   # 101–200     → ₹5.00/unit
    (500, 7.00),   # 201–500     → ₹7.00/unit
]
TARIFF_ABOVE = 9.00  # 500+ units → ₹9.00/unit
FIXED_CHARGES = 0    # No fixed charges

ser = None

# Live sensor data
data = {"voltage": 0, "current": 0, "power": 0, "energy": 0}

# Live graph history (last 20 points)
history = {"time": [], "voltage": [], "current": [], "power": []}

# -------- PERSISTENT LOG HELPERS --------
def load_log():
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE, 'r') as f:
                d = json.load(f)
                # Migrate old logs that don't have new keys
                d.setdefault("energy_offset", 0.0)
                d.setdefault("last_arduino_energy", 0.0)
                d.setdefault("last_total_energy", 0.0)
                d.setdefault("days", {})
                d.setdefault("months", {})
                return d
        except Exception:
            pass
    return {
        "energy_offset": 0.0,       # kWh from all previous Arduino sessions
        "last_arduino_energy": 0.0, # last reading received from Arduino
        "last_total_energy": 0.0,   # last computed total (offset + arduino)
        "days": {},
        "months": {}
    }

def save_log(log):
    try:
        with open(LOG_FILE, 'w') as f:
            json.dump(log, f, indent=2)
    except Exception as e:
        print(f"⚠️ Log save error: {e}")

log = load_log()

# -------- BILL CALCULATOR --------
def calc_bill(units):
    """Calculate electricity bill using Indian domestic tariff slabs."""
    bill = 0.0
    remaining = units
    prev_limit = 0
    for limit, rate in TARIFF_SLABS:
        slab_size = limit - prev_limit
        if remaining <= 0:
            break
        consumed = min(remaining, slab_size)
        bill += consumed * rate
        remaining -= consumed
        prev_limit = limit
    if remaining > 0:
        bill += remaining * TARIFF_ABOVE
    return round(bill + FIXED_CHARGES, 2)

# -------- LOG UPDATER --------
def update_log(arduino_kwh):
    """
    Handles Arduino power-cut persistence:
    - If Arduino restarted (energy dropped), we save the old reading as an
      offset so the total never goes back to 0.
    - total_energy = energy_offset + current_arduino_reading
    """
    global log, data

    last_arduino  = log.get("last_arduino_energy", arduino_kwh)
    energy_offset = log.get("energy_offset", 0.0)

    # ⚡ Detect Arduino reset: energy reading dropped significantly
    if arduino_kwh < last_arduino - 0.0001:
        print(f"🔄 Arduino reset detected! Was {last_arduino:.6f} kWh → saving as offset")
        energy_offset = round(energy_offset + last_arduino, 6)
        log["energy_offset"] = energy_offset

    total_kwh = round(energy_offset + arduino_kwh, 6)

    # Update the displayed total energy
    data["energy"] = total_kwh

    # Compute delta from last known total for day/month accumulation
    last_total = log.get("last_total_energy", total_kwh)
    delta = max(0.0, total_kwh - last_total)

    today = date.today().isoformat()
    month = today[:7]

    log["days"][today]   = round(log["days"].get(today, 0.0) + delta, 6)
    log["months"][month] = round(log["months"].get(month, 0.0) + delta, 6)

    log["last_arduino_energy"] = arduino_kwh
    log["last_total_energy"]   = total_kwh
    save_log(log)

# -------- SERIAL READER --------
def read_serial():
    global data, history, ser, log
    update_interval = 0      # Only update log every 10 seconds
    while True:
        if ser is None or not ser.is_open:
            try:
                ports = list(serial.tools.list_ports.comports())
                port_to_use = DEFAULT_PORT
                if not any(p.device == DEFAULT_PORT for p in ports):
                    for p in ports:
                        if any(k in p.description for k in ["Arduino", "USB Serial", "CH340"]):
                            port_to_use = p.device
                            print(f"📡 Auto-detected on {port_to_use}")
                            break
                ser = serial.Serial(port_to_use, BAUD_RATE, timeout=1)
                print(f"✅ Connected to {port_to_use}")
            except serial.SerialException as e:
                if "Access is denied" in str(e) or "PermissionError" in str(e):
                    print(f"🔒 COM14 in use (close Arduino IDE/Serial Monitor). Retrying in 5s...")
                else:
                    print(f"❌ Serial Error: {e}. Retrying in 5s...")
                time.sleep(5)
                continue
            except Exception as e:
                print(f"❌ Unexpected Error: {e}. Retrying in 5s...")
                time.sleep(5)
                continue

        try:
            line = ser.readline().decode(errors='ignore').strip()
            if not line:
                continue

            v = re.search(r'Voltage:\s*([\d.]+)', line)
            c = re.search(r'Current:\s*([\d.]+)', line)
            p = re.search(r'Power:\s*([\d.]+)', line)
            e = re.search(r'Units:\s*([\d.]+)', line)

            if v and c and p and e:
                arduino_kwh = float(e.group(1))

                data["voltage"] = float(v.group(1))
                data["current"] = float(c.group(1))
                data["power"]   = float(p.group(1))
                # data["energy"] is set inside update_log (includes offset)

                # Update live history
                history["time"].append(time.strftime("%H:%M:%S"))
                history["voltage"].append(data["voltage"])
                history["current"].append(data["current"])
                history["power"].append(data["power"])
                if len(history["time"]) > 20:
                    for key in history:
                        history[key].pop(0)

                # Update log every 10 seconds (saves to disk + updates total energy)
                update_interval += 1
                if update_interval >= 10:
                    update_log(arduino_kwh)
                    update_interval = 0
                else:
                    # Still keep displayed energy in sync even between saves
                    offset = log.get("energy_offset", 0.0)
                    data["energy"] = round(offset + arduino_kwh, 6)

        except Exception as err:
            print(f"⚠️ Read Error: {err}")
            try:
                ser.close()
            except Exception:
                pass
            ser = None
            time.sleep(2)

threading.Thread(target=read_serial, daemon=True).start()

# -------- HTML DASHBOARD --------
HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>⚡ Energy Meter Dashboard</title>
<meta name="description" content="Real-time energy monitoring with electricity bill calculator and usage charts">
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;600;700;800&display=swap" rel="stylesheet">
<style>
  :root {
    --bg: #0a0a0f;
    --surface: #13131a;
    --surface2: #1a1a26;
    --border: #2a2a40;
    --accent: #7c3aed;
    --accent2: #06b6d4;
    --green: #10b981;
    --yellow: #f59e0b;
    --red: #ef4444;
    --text: #f1f5f9;
    --muted: #94a3b8;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    font-family: 'Outfit', sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
  }

  /* HEADER */
  header {
    background: linear-gradient(135deg, #1e1b4b 0%, #0f172a 50%, #0c1a2e 100%);
    border-bottom: 1px solid var(--border);
    padding: 20px 32px;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  header h1 { font-size: 1.6rem; font-weight: 800; }
  header h1 span { color: #a78bfa; }
  .live-badge {
    background: rgba(16,185,129,0.15);
    border: 1px solid var(--green);
    color: var(--green);
    padding: 4px 14px;
    border-radius: 20px;
    font-size: 0.78rem;
    font-weight: 600;
    letter-spacing: 1px;
    display: flex; align-items: center; gap: 6px;
  }
  .live-dot {
    width: 7px; height: 7px;
    background: var(--green);
    border-radius: 50%;
    animation: pulse 1.4s infinite;
  }
  @keyframes pulse {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.4; transform: scale(0.7); }
  }

  main { padding: 28px 32px; max-width: 1400px; margin: 0 auto; }

  /* SECTION TITLE */
  .section-title {
    font-size: 0.75rem;
    font-weight: 700;
    letter-spacing: 2px;
    text-transform: uppercase;
    color: var(--muted);
    margin-bottom: 16px;
    display: flex; align-items: center; gap: 10px;
  }
  .section-title::after {
    content: '';
    flex: 1;
    height: 1px;
    background: var(--border);
  }

  /* LIVE METRICS */
  .metrics-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 16px;
    margin-bottom: 32px;
  }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 22px 24px;
    transition: transform 0.2s, border-color 0.2s;
    position: relative;
    overflow: hidden;
  }
  .card::before {
    content: '';
    position: absolute; top: 0; left: 0; right: 0;
    height: 3px;
  }
  .card.v::before { background: linear-gradient(90deg, #7c3aed, #a78bfa); }
  .card.c::before { background: linear-gradient(90deg, #0891b2, #06b6d4); }
  .card.p::before { background: linear-gradient(90deg, #d97706, #f59e0b); }
  .card.e::before { background: linear-gradient(90deg, #059669, #10b981); }
  .card:hover { transform: translateY(-3px); border-color: #3a3a56; }
  .card-label { font-size: 0.78rem; font-weight: 600; color: var(--muted); letter-spacing: 1px; text-transform: uppercase; margin-bottom: 8px; }
  .card-value { font-size: 2rem; font-weight: 800; line-height: 1; }
  .card-unit  { font-size: 0.85rem; color: var(--muted); margin-top: 4px; }
  .card.v .card-value { color: #a78bfa; }
  .card.c .card-value { color: #22d3ee; }
  .card.p .card-value { color: #fbbf24; }
  .card.e .card-value { color: #34d399; }

  /* BILL + USAGE SECTION */
  .bill-usage-grid {
    display: grid;
    grid-template-columns: 1fr 2fr;
    gap: 16px;
    margin-bottom: 32px;
  }
  @media (max-width: 900px) {
    .bill-usage-grid { grid-template-columns: 1fr; }
  }

  /* BILL CARD */
  .bill-card {
    background: linear-gradient(135deg, #1e1b4b 0%, var(--surface) 100%);
    border: 1px solid #3730a3;
    border-radius: 16px;
    padding: 28px;
    display: flex; flex-direction: column; gap: 12px;
  }
  .bill-title { font-size: 0.85rem; font-weight: 700; color: #a78bfa; letter-spacing: 1px; text-transform: uppercase; }
  .bill-amount {
    font-size: 3rem;
    font-weight: 800;
    color: #fff;
    line-height: 1;
  }
  .bill-amount span { font-size: 1.6rem; color: #a78bfa; }
  .bill-sub { font-size: 0.82rem; color: var(--muted); }
  .bill-breakdown { margin-top: 8px; border-top: 1px solid var(--border); padding-top: 12px; display: flex; flex-direction: column; gap: 6px; }
  .bill-row { display: flex; justify-content: space-between; font-size: 0.84rem; }
  .bill-row .lbl { color: var(--muted); }
  .bill-row .val { font-weight: 600; color: var(--text); }
  .bill-row .val.highlight { color: #a78bfa; }

  /* USAGE SUMMARY */
  .usage-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 24px;
    display: flex; flex-direction: column; gap: 16px;
  }
  .usage-stats { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
  .usage-stat {
    background: var(--surface2);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px;
    text-align: center;
  }
  .usage-stat .u-label { font-size: 0.75rem; color: var(--muted); text-transform: uppercase; letter-spacing: 1px; margin-bottom: 6px; }
  .usage-stat .u-value { font-size: 1.5rem; font-weight: 800; }
  .usage-stat .u-unit  { font-size: 0.75rem; color: var(--muted); }
  .usage-stat.today .u-value  { color: #34d399; }
  .usage-stat.month .u-value  { color: #60a5fa; }
  .usage-stat.proj  .u-value  { color: #fb923c; }

  /* CHARTS */
  .charts-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px;
    margin-bottom: 32px;
  }
  @media (max-width: 900px) {
    .charts-grid { grid-template-columns: 1fr; }
  }
  .chart-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 24px;
  }
  .chart-card h3 { font-size: 0.95rem; font-weight: 700; margin-bottom: 18px; color: var(--text); }
  .chart-wrap { position: relative; height: 220px; }

  /* LIVE LINE CHART */
  .live-chart-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 24px;
    margin-bottom: 32px;
  }
  .live-chart-card h3 { font-size: 0.95rem; font-weight: 700; margin-bottom: 18px; }
  .live-chart-wrap { position: relative; height: 250px; }

  /* TARIFF TABLE */
  .tariff-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 24px;
    margin-bottom: 32px;
  }
  .tariff-card h3 { font-size: 0.95rem; font-weight: 700; margin-bottom: 16px; }
  table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  th { color: var(--muted); font-weight: 600; text-transform: uppercase; font-size: 0.75rem; letter-spacing: 1px; padding: 8px 12px; border-bottom: 1px solid var(--border); text-align: left; }
  td { padding: 10px 12px; border-bottom: 1px solid #1e1e2e; }
  tr:last-child td { border-bottom: none; }
  tr.active-slab td { background: rgba(124,58,237,0.12); color: #a78bfa; font-weight: 600; }
  .rate-pill { background: rgba(16,185,129,0.15); color: var(--green); border-radius: 20px; padding: 2px 10px; font-size: 0.8rem; font-weight: 600; }

  footer { text-align: center; color: var(--muted); font-size: 0.78rem; padding: 20px; border-top: 1px solid var(--border); }
</style>
</head>
<body>

<header>
  <h1>⚡ Energy <span>Dashboard</span></h1>
  <div class="live-badge"><div class="live-dot"></div> LIVE</div>
</header>

<main>

  <!-- LIVE METRICS -->
  <div class="section-title">Live Readings</div>
  <div class="metrics-grid">
    <div class="card v"><div class="card-label">Voltage</div><div class="card-value" id="voltage">0.00</div><div class="card-unit">Volts (V)</div></div>
    <div class="card c"><div class="card-label">Current</div><div class="card-value" id="current">0.000</div><div class="card-unit">Amperes (A)</div></div>
    <div class="card p"><div class="card-label">Power</div><div class="card-value" id="power">0.00</div><div class="card-unit">Watts (W)</div></div>
    <div class="card e"><div class="card-label">Total Energy</div><div class="card-value" id="energy">0.000000</div><div class="card-unit">kWh (Units)</div></div>
  </div>

  <!-- BILL + USAGE -->
  <div class="section-title">Electricity Bill & Usage</div>
  <div class="bill-usage-grid">

    <div class="bill-card">
      <div class="bill-title">💰 Estimated Monthly Bill</div>
      <div class="bill-amount" id="bill-amount"><span>₹</span>0.00</div>
      <div class="bill-sub">Based on current month consumption + fixed charges</div>
      <div class="bill-breakdown">
        <div class="bill-row"><span class="lbl">Monthly Units</span><span class="val highlight" id="bill-units">0.000 kWh</span></div>
        <div class="bill-row"><span class="lbl">Energy Cost</span><span class="val" id="bill-energy-cost">₹0.00</span></div>
        <div class="bill-row"><span class="lbl">Fixed Charges</span><span class="val">₹100.00</span></div>
        <div class="bill-row"><span class="lbl">Projected (30d)</span><span class="val highlight" id="bill-projected">₹0.00</span></div>
      </div>
    </div>

    <div class="usage-card">
      <div class="usage-stats">
        <div class="usage-stat today">
          <div class="u-label">Today</div>
          <div class="u-value" id="today-units">0.000</div>
          <div class="u-unit">kWh</div>
        </div>
        <div class="usage-stat month">
          <div class="u-label">This Month</div>
          <div class="u-value" id="month-units">0.000</div>
          <div class="u-unit">kWh</div>
        </div>
        <div class="usage-stat proj">
          <div class="u-label">Projected/Month</div>
          <div class="u-value" id="proj-units">0.000</div>
          <div class="u-unit">kWh</div>
        </div>
      </div>

      <!-- Daily mini chart inside usage card -->
      <div class="chart-wrap">
        <canvas id="daily-chart"></canvas>
      </div>
    </div>

  </div>

  <!-- MONTHLY CHART -->
  <div class="section-title">Monthly Usage History</div>
  <div class="chart-card" style="margin-bottom:24px;">
    <h3>📅 Monthly Consumption (kWh)</h3>
    <div class="chart-wrap" style="height:240px;">
      <canvas id="monthly-chart"></canvas>
    </div>
  </div>

  <!-- LIVE LINE CHART -->
  <div class="section-title">Live Waveform</div>
  <div class="live-chart-card">
    <h3>📈 Real-time Voltage / Current / Power</h3>
    <div class="live-chart-wrap">
      <canvas id="live-chart"></canvas>
    </div>
  </div>

  <!-- TARIFF TABLE -->
  <div class="section-title">Tariff Slabs</div>
  <div class="tariff-card">
    <h3>🏷️ Indian Domestic Electricity Tariff</h3>
    <table>
      <thead>
        <tr><th>Slab</th><th>Units</th><th>Rate (₹/unit)</th><th>Status</th></tr>
      </thead>
      <tbody id="tariff-body">
        <tr><td>Slab 1</td><td>0 – 100 <span style="color:#10b981;font-size:0.75rem;font-weight:700;">🎁 FREE</span></td><td><span class="rate-pill" style="background:rgba(16,185,129,0.2);color:#10b981;">₹0.00</span></td><td id="s1">–</td></tr>
        <tr><td>Slab 2</td><td>101 – 200</td><td><span class="rate-pill">₹5.00</span></td><td id="s2">–</td></tr>
        <tr><td>Slab 3</td><td>201 – 500</td><td><span class="rate-pill">₹7.00</span></td><td id="s3">–</td></tr>
        <tr><td>Slab 4</td><td>500+</td><td><span class="rate-pill">₹9.00</span></td><td id="s4">–</td></tr>
      </tbody>
    </table>
  </div>

</main>
<footer>⚡ Energy Monitor • Arduino + Flask • Data refreshes every second</footer>

<script>
// Chart defaults
Chart.defaults.color = '#94a3b8';
Chart.defaults.font.family = 'Outfit';

// ---- LIVE LINE CHART ----
const liveChart = new Chart(document.getElementById('live-chart'), {
  type: 'line',
  data: {
    labels: [],
    datasets: [
      { label: 'Voltage (V)', data: [], borderColor: '#a78bfa', backgroundColor: 'rgba(167,139,250,0.08)', borderWidth: 2, tension: 0.4, pointRadius: 0 },
      { label: 'Current (A)', data: [], borderColor: '#22d3ee', backgroundColor: 'rgba(34,211,238,0.08)', borderWidth: 2, tension: 0.4, pointRadius: 0 },
      { label: 'Power (W)',   data: [], borderColor: '#fbbf24', backgroundColor: 'rgba(251,191,36,0.08)',  borderWidth: 2, tension: 0.4, pointRadius: 0 }
    ]
  },
  options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'top' } }, scales: { x: { grid: { color: '#1e1e2e' } }, y: { grid: { color: '#1e1e2e' } } } }
});

// ---- DAILY BAR CHART ----
const dailyChart = new Chart(document.getElementById('daily-chart'), {
  type: 'bar',
  data: {
    labels: [],
    datasets: [{ label: 'kWh/day', data: [], backgroundColor: 'rgba(52,211,153,0.7)', borderColor: '#10b981', borderWidth: 1, borderRadius: 6 }]
  },
  options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { grid: { color: '#1e1e2e' } }, y: { grid: { color: '#1e1e2e' }, beginAtZero: true } } }
});

// ---- MONTHLY BAR CHART ----
const monthlyChart = new Chart(document.getElementById('monthly-chart'), {
  type: 'bar',
  data: {
    labels: [],
    datasets: [{ label: 'kWh/month', data: [], backgroundColor: 'rgba(96,165,250,0.7)', borderColor: '#3b82f6', borderWidth: 1, borderRadius: 8 }]
  },
  options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { grid: { color: '#1e1e2e' } }, y: { grid: { color: '#1e1e2e' }, beginAtZero: true } } }
});

// ---- UPDATE FUNCTION ----
function updateSlab(monthUnits) {
  const rows = ['s1','s2','s3','s4'];
  rows.forEach(id => { document.getElementById(id).textContent = '–'; document.getElementById(id).parentElement.classList.remove('active-slab'); });
  if (monthUnits <= 100)      { document.getElementById('s1').textContent = '✅ Active (FREE)'; document.getElementById('s1').parentElement.classList.add('active-slab'); }
  else if (monthUnits <= 200) { document.getElementById('s2').textContent = '✅ Active'; document.getElementById('s2').parentElement.classList.add('active-slab'); }
  else if (monthUnits <= 500) { document.getElementById('s3').textContent = '✅ Active'; document.getElementById('s3').parentElement.classList.add('active-slab'); }
  else                         { document.getElementById('s4').textContent = '✅ Active'; document.getElementById('s4').parentElement.classList.add('active-slab'); }
}

function updateData() {
  fetch('/data')
    .then(r => r.json())
    .then(d => {
      // Live cards
      document.getElementById('voltage').textContent = d.data.voltage.toFixed(2);
      document.getElementById('current').textContent = d.data.current.toFixed(3);
      document.getElementById('power').textContent   = d.data.power.toFixed(2);
      document.getElementById('energy').textContent  = d.data.energy.toFixed(6);

      // Bill
      document.getElementById('bill-amount').innerHTML = '<span>₹</span>' + d.bill.total.toFixed(2);
      document.getElementById('bill-units').textContent = d.usage.month_kwh.toFixed(4) + ' kWh';
      document.getElementById('bill-energy-cost').textContent = '₹' + (d.bill.total - 100).toFixed(2);
      document.getElementById('bill-projected').textContent = '₹' + d.bill.projected.toFixed(2);

      // Usage stats
      document.getElementById('today-units').textContent = d.usage.today_kwh.toFixed(4);
      document.getElementById('month-units').textContent = d.usage.month_kwh.toFixed(4);
      document.getElementById('proj-units').textContent  = d.usage.projected_kwh.toFixed(4);

      // Slab highlight
      updateSlab(d.usage.month_kwh);

      // Live chart
      liveChart.data.labels = d.history.time;
      liveChart.data.datasets[0].data = d.history.voltage;
      liveChart.data.datasets[1].data = d.history.current;
      liveChart.data.datasets[2].data = d.history.power;
      liveChart.update('none');

      // Daily chart
      dailyChart.data.labels   = d.daily.labels;
      dailyChart.data.datasets[0].data = d.daily.values;
      dailyChart.update('none');

      // Monthly chart
      monthlyChart.data.labels = d.monthly.labels;
      monthlyChart.data.datasets[0].data = d.monthly.values;
      monthlyChart.update('none');
    });
}

setInterval(updateData, 1000);
updateData();
</script>
</body>
</html>
"""

# -------- API ENDPOINTS --------
@app.route('/')
def home():
    return render_template_string(HTML)

@app.route('/data')
def get_data():
    global log

    today = date.today().isoformat()
    month = today[:7]

    today_kwh = log.get("days", {}).get(today, 0.0)
    month_kwh = log.get("months", {}).get(month, 0.0)

    # Projection: extrapolate today's usage to 30 days
    day_num = date.today().day  # day of month (1–31)
    projected_kwh = (month_kwh / day_num * 30) if day_num > 0 else 0.0

    # Bill calculations
    bill_total = calc_bill(month_kwh)
    proj_bill  = calc_bill(projected_kwh)

    # Last 7 days
    from datetime import timedelta
    daily_labels, daily_values = [], []
    for i in range(6, -1, -1):
        d = (date.today() - timedelta(days=i)).isoformat()
        lbl = d[5:]  # MM-DD
        daily_labels.append(lbl)
        daily_values.append(round(log.get("days", {}).get(d, 0.0), 4))

    # Last 6 months
    monthly_labels, monthly_values = [], []
    from datetime import date as dt
    for i in range(5, -1, -1):
        month_offset = date.today().month - i
        year_offset  = date.today().year
        while month_offset <= 0:
            month_offset += 12
            year_offset  -= 1
        key = f"{year_offset}-{month_offset:02d}"
        monthly_labels.append(key)
        monthly_values.append(round(log.get("months", {}).get(key, 0.0), 4))

    return jsonify({
        "data": data,
        "history": history,
        "usage": {
            "today_kwh": today_kwh,
            "month_kwh": month_kwh,
            "projected_kwh": round(projected_kwh, 4)
        },
        "bill": {
            "total": bill_total,
            "projected": round(proj_bill, 2)
        },
        "daily": {
            "labels": daily_labels,
            "values": daily_values
        },
        "monthly": {
            "labels": monthly_labels,
            "values": monthly_values
        }
    })

# -------- RUN --------
if __name__ == "__main__":
    # use_reloader=False is IMPORTANT — Flask's reloader starts the app twice
    # which creates two threads both trying to open COM14, causing "Access Denied"
    app.run(debug=True, use_reloader=False)
