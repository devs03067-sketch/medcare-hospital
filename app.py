from datetime import datetime, timezone
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

# Single source of truth (deploy on Render with --workers 1 so GET and POST share state)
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

HTML_PAGE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MedCare Hospital — Smart Patient Vitals</title>
  <style>
    :root {
      --bg: #f1f5f9;
      --surface: #ffffff;
      --surface-alt: #f8fafc;
      --border: #e2e8f0;
      --text: #0f172a;
      --muted: #64748b;
      --teal: #0d9488;
      --teal-soft: #ccfbf1;
      --red: #dc2626;
      --red-soft: #fee2e2;
      --amber: #d97706;
      --amber-soft: #fef3c7;
      --green: #16a34a;
      --green-soft: #dcfce7;
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
    }

    .topbar {
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      padding: 14px 24px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      position: sticky;
      top: 0;
      z-index: 10;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }

    .brand-badge {
      width: 38px;
      height: 38px;
      border-radius: 10px;
      background: var(--teal);
      color: #fff;
      display: grid;
      place-items: center;
      font-weight: 800;
      font-size: 1.1rem;
    }

    .brand-title {
      font-size: 1.1rem;
      font-weight: 700;
      line-height: 1.2;
    }

    .brand-sub {
      font-size: 0.78rem;
      color: var(--muted);
    }

    .status-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      font-size: 0.82rem;
    }

    .pill {
      padding: 5px 10px;
      border-radius: 999px;
      font-weight: 600;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      color: var(--muted);
    }

    .pill.live {
      background: var(--green-soft);
      border-color: #bbf7d0;
      color: var(--green);
    }

    .pill.warn {
      background: var(--amber-soft);
      border-color: #fde68a;
      color: var(--amber);
    }

    .container {
      max-width: 1180px;
      margin: 24px auto;
      padding: 0 20px 36px;
    }

    .section-header {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 14px;
    }

    .section-header h2 {
      margin: 0;
      font-size: 1.05rem;
      font-weight: 700;
    }

    .section-header span {
      font-size: 0.82rem;
      color: var(--muted);
    }

    .vitals-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }

    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 18px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }

    .card-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 10px;
    }

    .card-title {
      font-size: 0.8rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
    }

    .chip {
      font-size: 0.72rem;
      font-weight: 700;
      padding: 3px 8px;
      border-radius: 999px;
      background: var(--surface-alt);
      color: var(--muted);
    }

    .chip.ok {
      background: var(--teal-soft);
      color: var(--teal);
    }

    .chip.off {
      background: var(--red-soft);
      color: var(--red);
    }

    .metric {
      font-size: 1.65rem;
      font-weight: 800;
      line-height: 1.2;
      margin-bottom: 6px;
      color: var(--text);
    }

    .metric.disconnected {
      font-size: 1.05rem;
      font-weight: 700;
      color: var(--red);
      padding: 6px 0;
    }

    .sub {
      font-size: 0.8rem;
      color: var(--muted);
    }

    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 18px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }

    .panel-title {
      font-size: 0.88rem;
      font-weight: 700;
      margin: 0 0 10px;
    }

    pre {
      margin: 0;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px;
      font-size: 0.8rem;
      overflow-x: auto;
      color: #334155;
    }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <div class="brand-badge">M+</div>
      <div>
        <div class="brand-title">MedCare Smart Hospital</div>
        <div class="brand-sub">Patient Wristband Telemetry &amp; Pre-Visit Vitals</div>
      </div>
    </div>
    <div class="status-bar">
      <span id="connPill" class="pill warn">Waiting for ESP32</span>
      <span id="lastSync" class="pill">Last update: —</span>
    </div>
  </header>

  <main class="container">
    <div class="section-header">
      <h2>Live Patient Vitals</h2>
      <span id="streamNote">Polling /api/vitals every 2 seconds</span>
    </div>

    <section class="vitals-grid">
      <div class="card">
        <div class="card-top">
          <span class="card-title">Body / Object Temp</span>
          <span id="tempChip" class="chip">MLX90614</span>
        </div>
        <div id="tempVal" class="metric disconnected">Sensor not connected</div>
        <div class="sub">Non-contact infrared (°C)</div>
      </div>

      <div class="card">
        <div class="card-top">
          <span class="card-title">Optical IR Signal</span>
          <span id="irChip" class="chip">HW-605</span>
        </div>
        <div id="irVal" class="metric disconnected">Sensor not connected</div>
        <div id="fingerSub" class="sub">Finger status: Unknown</div>
      </div>

      <div class="card">
        <div class="card-top">
          <span class="card-title">ECG Telemetry</span>
          <span id="ecgChip" class="chip">AD8232</span>
        </div>
        <div id="ecgVal" class="metric disconnected">Sensor not connected</div>
        <div id="ecgSub" class="sub">Leads status: Unknown</div>
      </div>

      <div class="card">
        <div class="card-top">
          <span class="card-title">GSR Skin Response</span>
          <span id="gsrChip" class="chip">GSR ADC</span>
        </div>
        <div id="gsrVal" class="metric disconnected">Sensor not connected</div>
        <div class="sub">Raw 12-bit analog reading</div>
      </div>

      <div class="card">
        <div class="card-top">
          <span class="card-title">Patient Motion</span>
          <span id="mpuChip" class="chip">MPU6050</span>
        </div>
        <div id="mpuVal" class="metric disconnected">Sensor not connected</div>
        <div class="sub">3-axis accelerometer state</div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-title">Latest Payload Received from ESP32 (/api/vitals)</div>
      <pre id="jsonBox">{}</pre>
    </section>
  </main>

  <script>
    function isConnected(v) {
      return v !== "Sensor not connected" && v !== null && v !== undefined;
    }

    function applyMetric(valEl, chipEl, rawVal, formattedConnected, disconnectedText = "Sensor not connected") {
      if (!isConnected(rawVal)) {
        valEl.textContent = disconnectedText;
        valEl.className = "metric disconnected";
        chipEl.className = "chip off";
        chipEl.textContent = "Disconnected";
      } else {
        valEl.textContent = formattedConnected;
        valEl.className = "metric";
        chipEl.className = "chip ok";
        chipEl.textContent = "Active";
      }
    }

    async function pollVitals() {
      try {
        const res = await fetch("/api/vitals", { cache: "no-store" });
        if (!res.ok) return;
        const d = await res.json();

        document.getElementById("jsonBox").textContent = JSON.stringify(d, null, 2);

        const pill = document.getElementById("connPill");
        const sync = document.getElementById("lastSync");
        if (d.updated_at) {
          pill.textContent = "ESP32 Connected";
          pill.className = "pill live";
          sync.textContent = "Last update: " + new Date(d.updated_at).toLocaleTimeString();
        } else {
          pill.textContent = "Waiting for ESP32";
          pill.className = "pill warn";
          sync.textContent = "Last update: —";
        }

        applyMetric(
          document.getElementById("tempVal"),
          document.getElementById("tempChip"),
          d.temp_c,
          typeof d.temp_c === "number" ? d.temp_c.toFixed(1) + " °C" : String(d.temp_c)
        );

        applyMetric(
          document.getElementById("irVal"),
          document.getElementById("irChip"),
          d.ir_raw,
          String(d.ir_raw)
        );
        document.getElementById("fingerSub").textContent =
          isConnected(d.ir_raw)
            ? (d.finger_present ? "Finger detected on sensor" : "No finger on sensor")
            : "Finger status: Unavailable";

        applyMetric(
          document.getElementById("ecgVal"),
          document.getElementById("ecgChip"),
          d.ecg_value,
          String(d.ecg_value)
        );
        document.getElementById("ecgSub").textContent =
          isConnected(d.ecg_value) && !d.ecg_leads_off
            ? "Electrodes attached"
            : "Leads off / disconnected";

        applyMetric(
          document.getElementById("gsrVal"),
          document.getElementById("gsrChip"),
          d.gsr_raw,
          String(d.gsr_raw)
        );

        const motionLabel = typeof d.patient_moving === "boolean"
          ? (d.patient_moving ? "MOVING" : "STILL")
          : String(d.patient_moving);
        applyMetric(
          document.getElementById("mpuVal"),
          document.getElementById("mpuChip"),
          d.patient_moving,
          motionLabel
        );
      } catch (e) {
        console.error("Poll failed:", e);
      }
    }

    pollVitals();
    setInterval(pollVitals, 2000);
  </script>
</body>
</html>
"""


@app.route("/", methods=["GET"])
def home():
    return render_template_string(HTML_PAGE)


@app.route("/api/vitals", methods=["POST"])
def post_vitals():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload"}), 400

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
