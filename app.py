from datetime import datetime, timezone
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

# Single source of truth (use --workers 1 on Render for in-memory storage)
latest_vitals = {
    "temp_c": "Sensor not connected",
    "ir_raw": "Sensor not connected",
    "finger_present": False,
    "ecg_value": "Sensor not connected",
    "ecg_leads_off": True,
    "gsr_raw": "Sensor not connected",
    "patient_moving": "Sensor not connected",
    "updated_at": None,
}

DASHBOARD_HTML = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MedCare Smart Hospital - Live Vitals</title>
  <style>
    body { font-family: system-ui, sans-serif; background: #0f172a; color: #f8fafc; margin: 0; padding: 24px; }
    h1 { margin: 0 0 8px; font-size: 1.6rem; }
    .meta { color: #94a3b8; font-size: 0.9rem; margin-bottom: 20px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 16px; }
    .label { color: #94a3b8; font-size: 0.85rem; margin-bottom: 8px; }
    .value { font-size: 1.3rem; font-weight: 700; word-break: break-word; }
    .off { color: #f87171; }
    .ok { color: #34d399; }
    pre { background: #020617; border: 1px solid #334155; border-radius: 8px; padding: 12px; overflow-x: auto; font-size: 0.85rem; margin-top: 20px; }
  </style>
</head>
<body>
  <h1>MedCare Smart Hospital — Live Vitals</h1>
  <div class="meta">Last updated: <span id="updated_at">Waiting for ESP32...</span></div>

  <div class="grid">
    <div class="card">
      <div class="label">Temperature (MLX90614)</div>
      <div class="value" id="temp_c">—</div>
    </div>
    <div class="card">
      <div class="label">IR Raw (HW-605 / MAX30102)</div>
      <div class="value" id="ir_raw">—</div>
    </div>
    <div class="card">
      <div class="label">Finger Detected</div>
      <div class="value" id="finger_present">—</div>
    </div>
    <div class="card">
      <div class="label">ECG Raw (AD8232)</div>
      <div class="value" id="ecg_value">—</div>
    </div>
    <div class="card">
      <div class="label">ECG Leads Off</div>
      <div class="value" id="ecg_leads_off">—</div>
    </div>
    <div class="card">
      <div class="label">GSR Raw</div>
      <div class="value" id="gsr_raw">—</div>
    </div>
    <div class="card">
      <div class="label">Patient Moving (MPU6050)</div>
      <div class="value" id="patient_moving">—</div>
    </div>
  </div>

  <pre id="raw_json">{}</pre>

  <script>
    function setVal(id, val, suffix = "") {
      const el = document.getElementById(id);
      if (val === "Sensor not connected" || val === null || val === undefined) {
        el.textContent = "Sensor not connected";
        el.className = "value off";
      } else {
        el.textContent = String(val) + suffix;
        el.className = "value ok";
      }
    }

    async function refresh() {
      try {
        const res = await fetch("/api/vitals", { cache: "no-store" });
        const d = await res.json();
        document.getElementById("updated_at").textContent = d.updated_at || "No data received yet";
        setVal("temp_c", d.temp_c, typeof d.temp_c === "number" ? " °C" : "");
        setVal("ir_raw", d.ir_raw);
        document.getElementById("finger_present").textContent = d.finger_present ? "Yes" : "No";
        document.getElementById("finger_present").className = d.finger_present ? "value ok" : "value";
        setVal("ecg_value", d.ecg_value);
        document.getElementById("ecg_leads_off").textContent = d.ecg_leads_off ? "Yes (Off)" : "No (Attached)";
        document.getElementById("ecg_leads_off").className = d.ecg_leads_off ? "value off" : "value ok";
        setVal("gsr_raw", d.gsr_raw);
        setVal("patient_moving", typeof d.patient_moving === "boolean" ? (d.patient_moving ? "MOVING" : "STILL") : d.patient_moving);
        document.getElementById("raw_json").textContent = JSON.stringify(d, null, 2);
      } catch (err) {
        console.error("Failed to fetch vitals:", err);
      }
    }

    refresh();
    setInterval(refresh, 2000);
  </script>
</body>
</html>
"""


@app.route("/", methods=["GET"])
def dashboard():
    return render_template_string(DASHBOARD_HTML)


@app.route("/api/vitals", methods=["POST"])
def receive_vitals():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload"}), 400

    # Strictly overwrite with what the ESP32 actually sent
    latest_vitals["temp_c"] = data.get("temp_c", "Sensor not connected")
    latest_vitals["ir_raw"] = data.get("ir_raw", "Sensor not connected")
    latest_vitals["finger_present"] = bool(data.get("finger_present", False))
    latest_vitals["ecg_value"] = data.get("ecg_value", "Sensor not connected")
    latest_vitals["ecg_leads_off"] = bool(data.get("ecg_leads_off", True))
    latest_vitals["gsr_raw"] = data.get("gsr_raw", "Sensor not connected")
    latest_vitals["patient_moving"] = data.get("patient_moving", "Sensor not connected")
    latest_vitals["updated_at"] = datetime.now(timezone.utc).isoformat()

    return jsonify({"status": "ok", "vitals": latest_vitals}), 200


@app.route("/api/vitals", methods=["GET"])
def get_vitals():
    return jsonify(latest_vitals), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
