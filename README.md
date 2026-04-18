# ⚡ Energy Meter Dashboard

A real-time electricity monitoring dashboard built with **Arduino + Python Flask**.

## Features

- 📊 **Live readings** — Voltage, Current, Power, Energy (kWh)
- 💰 **Auto bill calculator** — Indian domestic tariff slabs (0–100 units **FREE**)
- 📅 **Daily & Monthly usage charts** — 7-day and 6-month history
- 🔄 **Persistent across power cuts** — Energy counter never resets to 0
- 📈 **Live waveform** — Real-time Voltage/Current/Power graph

## Tariff Slabs

| Slab | Units | Rate |
|------|-------|------|
| 1 | 0 – 100 | 🎁 FREE |
| 2 | 101 – 200 | ₹5.00/unit |
| 3 | 201 – 500 | ₹7.00/unit |
| 4 | 500+ | ₹9.00/unit |

## Hardware Required

- Arduino Uno
- PZEM-004T or similar energy meter module
- USB cable

## Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

2. Upload energy meter sketch to Arduino (sends `Voltage: X, Current: X, Power: X, Units: X` over Serial)

3. Check your COM port in Device Manager and update `DEFAULT_PORT` in `energy.py`

4. Run the dashboard:
   ```bash
   python energy.py
   ```

5. Open browser at **http://127.0.0.1:5000**

## Data Persistence

Energy data is saved to `energy_log.json` locally. If the Arduino loses power and restarts, the dashboard automatically detects the reset and continues accumulating from the last saved value.
