from flask import Flask, request, jsonify, render_template_string, session, make_response
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
import sqlite3
import time
import re

app = Flask(__name__)
app.secret_key = "hospital-opd-secret-key-change-me"
DB_FILE = "hospital_records.db"

SENSOR_NOT_CONNECTED = "Sensor not connected"
last_esp32_heartbeat = 0

# Pulse peak detection state for HW-605 IR signal
_ir_samples = []
_beat_times_ms = []
_last_peak_ms = 0
_last_above_thresh = False

max_vitals = {
    "temp_c": None,
    "heart_rate": None,
    "ecg_value": None,
    "stress_pct": None,
}

active_session = {
    "patient_id": "P-1001",
    "patient_name": "Walk-In Patient",
    "live": {},
    "max": dict(max_vitals),
}


def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS doctors (
            email TEXT PRIMARY KEY,
            doctor_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS records (
            patient_id TEXT PRIMARY KEY,
            patient_name TEXT,
            temp_c TEXT,
            heart_rate TEXT,
            bp_sys INTEGER,
            bp_dia INTEGER,
            ecg_status TEXT,
            stress_pct TEXT,
            stability TEXT,
            updated_at TEXT
        )
    """)
    conn.commit()
    conn.close()


init_db()


def is_valid_gmail(email):
    return bool(re.match(r"^[a-zA-Z0-9._%+-]+@gmail\.com$", email.strip().lower()))


def is_num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def normalize_sensor_field(val):
    if val is None:
        return SENSOR_NOT_CONNECTED
    if isinstance(val, str):
        cleaned = val.strip()
        if not cleaned or cleaned.lower() in ("n/a", "not found", "sensor not connected"):
            return SENSOR_NOT_CONNECTED
        return cleaned
    return val


def compute_heart_rate(payload):
    global _ir_samples, _beat_times_ms, _last_peak_ms, _last_above_thresh

    # If ESP32 explicitly sends a valid numeric heart_rate, use it
    raw_hr = payload.get("heart_rate")
    if is_num(raw_hr) and 35 <= raw_hr <= 220:
        return round(float(raw_hr))

    ir_raw = payload.get("ir_raw")
    finger_present = bool(payload.get("finger_present", False))

    if ir_raw == SENSOR_NOT_CONNECTED or not is_num(ir_raw):
        return SENSOR_NOT_CONNECTED

    ir_val = float(ir_raw)
    if not finger_present and ir_val <= 50000:
        _ir_samples.clear()
        _beat_times_ms.clear()
        _last_above_thresh = False
        return "--"

    now_ms = int(time.time() * 1000)
    _ir_samples.append(ir_val)
    if len(_ir_samples) > 30:
        _ir_samples.pop(0)

    if len(_ir_samples) < 8:
        return "--"

    mean_ir = sum(_ir_samples) / len(_ir_samples)
    peak_thresh = mean_ir + max(250.0, 0.004 * mean_ir)

    if ir_val > peak_thresh and not _last_above_thresh:
        _last_above_thresh = True
        if _last_peak_ms == 0 or (now_ms - _last_peak_ms) >= 350:
            _last_peak_ms = now_ms
            _beat_times_ms.append(now_ms)
            _beat_times_ms = [t for t in _beat_times_ms if (now_ms - t) <= 15000]
    elif ir_val < mean_ir:
        _last_above_thresh = False

    if len(_beat_times_ms) >= 2:
        intervals_s = [
            (_beat_times_ms[i] - _beat_times_ms[i - 1]) / 1000.0
            for i in range(1, len(_beat_times_ms))
            if 0.35 <= (_beat_times_ms[i] - _beat_times_ms[i - 1]) / 1000.0 <= 2.0
        ]
        if intervals_s:
            bpm = round(60.0 / (sum(intervals_s) / len(intervals_s)))
            if 40 <= bpm <= 200:
                return bpm

    return "--"


def update_max_vitals(live_data):
    temp_v = live_data.get("temp_c")
    if is_num(temp_v):
        t_float = round(float(temp_v), 1)
        if max_vitals["temp_c"] is None or t_float > max_vitals["temp_c"]:
            max_vitals["temp_c"] = t_float

    hr_v = live_data.get("heart_rate")
    if is_num(hr_v):
        hr_int = int(hr_v)
        if max_vitals["heart_rate"] is None or hr_int > max_vitals["heart_rate"]:
            max_vitals["heart_rate"] = hr_int

    ecg_v = live_data.get("ecg_value")
    if is_num(ecg_v) and not live_data.get("ecg_leads_off", True):
        ecg_int = int(ecg_v)
        if max_vitals["ecg_value"] is None or ecg_int > max_vitals["ecg_value"]:
            max_vitals["ecg_value"] = ecg_int

    gsr_v = live_data.get("gsr_raw")
    if is_num(gsr_v):
        pct = min(100, max(0, round((float(gsr_v) / 4095.0) * 100)))
        if max_vitals["stress_pct"] is None or pct > max_vitals["stress_pct"]:
            max_vitals["stress_pct"] = pct

    active_session["max"] = dict(max_vitals)


HTML_APP = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>MedCare General Hospital — Pre-Checkup Portal</title>
  <style>
    :root {
      --bg: #f4f7fb;
      --surface: #ffffff;
      --ink: #0f172a;
      --sub: #64748b;
      --line: #e2e8f0;
      --brand: #0b5ed7;
      --brand-dark: #084298;
      --teal: #0d9488;
      --ok: #15803d; --ok-bg: #dcfce7;
      --warn: #b45309; --warn-bg: #fef3c7;
      --bad: #b91c1c; --bad-bg: #fee2e2;
    }

    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }

    .topbar {
      background: var(--surface);
      border-bottom: 1px solid var(--line);
      padding: 14px 32px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 14px;
    }
    .hospital-logo {
      display: flex;
      align-items: center;
      gap: 14px;
      cursor: pointer;
    }
    .hospital-title {
      font-size: 1.22rem;
      font-weight: 800;
      color: var(--ink);
      letter-spacing: -0.02em;
      line-height: 1.15;
    }
    .hospital-sub {
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--teal);
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }

    .top-right { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }

    .conn-badge {
      display: inline-flex; align-items: center; gap: 8px;
      padding: 7px 14px; border-radius: 999px;
      font-size: 0.82rem; font-weight: 700;
      background: var(--bad-bg); color: var(--bad);
    }
    .conn-badge.online { background: var(--ok-bg); color: var(--ok); }
    .dot { width: 9px; height: 9px; border-radius: 50%; background: currentColor; }

    .doc-pill {
      background: #eff6ff; color: var(--brand-dark);
      padding: 6px 14px; border-radius: 999px;
      font-size: 0.84rem; font-weight: 700;
      display: inline-flex; align-items: center; gap: 10px;
    }

    .wrap { max-width: 1140px; margin: 34px auto; padding: 0 22px; }

    .welcome { text-align: center; margin-bottom: 34px; }
    .welcome h1 { margin: 0 0 6px; font-size: 1.85rem; letter-spacing: -0.02em; }
    .welcome p { margin: 0; color: var(--sub); font-size: 1rem; }

    .menu-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr));
      gap: 24px; max-width: 820px; margin: 0 auto;
    }
    .menu-card {
      background: var(--surface); border: 1px solid var(--line);
      border-radius: 18px; padding: 34px 28px; cursor: pointer;
      transition: 0.18s ease;
      box-shadow: 0 4px 16px rgba(15, 23, 42, 0.04);
    }
    .menu-card:hover {
      border-color: var(--brand);
      transform: translateY(-3px);
      box-shadow: 0 12px 26px rgba(11, 94, 215, 0.09);
    }
    .icon-circle {
      width: 54px; height: 54px; border-radius: 14px;
      display: flex; align-items: center; justify-content: center;
      margin-bottom: 18px;
    }
    .menu-card h2 { margin: 0 0 8px; font-size: 1.3rem; }
    .menu-card p { margin: 0 0 18px; color: var(--sub); font-size: 0.94rem; line-height: 1.5; }
    .role-tag {
      display: inline-block; font-size: 0.78rem; font-weight: 700;
      padding: 5px 12px; border-radius: 999px; background: #f1f5f9; color: var(--sub);
    }

    .nav-bar {
      display: flex; justify-content: space-between; align-items: center;
      margin-bottom: 20px; flex-wrap: wrap; gap: 10px;
    }
    .btn {
      border: none; border-radius: 10px; padding: 11px 20px;
      font-size: 0.92rem; font-weight: 700; cursor: pointer;
    }
    .btn-back { background: #e2e8f0; color: var(--ink); }
    .btn-blue { background: var(--brand); color: #fff; }
    .btn-blue:hover { background: var(--brand-dark); }
    .btn-teal { background: var(--teal); color: #fff; font-size: 1rem; padding: 13px 26px; }
    .btn-teal:hover { background: #0f766e; }
    .btn-out { background: var(--bad-bg); color: var(--bad); padding: 4px 10px; font-size: 0.76rem; border-radius: 999px; }

    .card-box {
      background: var(--surface); border: 1px solid var(--line);
      border-radius: 16px; padding: 22px 24px; margin-bottom: 20px;
    }
    .section-head {
      font-size: 0.85rem; font-weight: 800; color: var(--brand);
      text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 14px;
    }
    .row { display: flex; gap: 14px; flex-wrap: wrap; align-items: flex-end; }
    .field { display: flex; flex-direction: column; gap: 6px; flex: 1; min-width: 170px; }
    label { font-size: 0.84rem; font-weight: 700; color: var(--sub); }
    input {
      width: 100%; padding: 11px 14px; border-radius: 10px;
      border: 1px solid var(--line); background: #f8fafc;
      font-size: 1rem; color: var(--ink);
    }
    input:focus { outline: none; border-color: var(--brand); background: #fff; }

    .vitals-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 18px; margin-bottom: 20px;
    }
    .vital {
      background: var(--surface); border: 1px solid var(--line);
      border-radius: 16px; padding: 22px 24px;
    }
    .v-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
    .v-label { font-size: 0.95rem; font-weight: 700; color: var(--ink); }
    .badge {
      font-size: 0.78rem; font-weight: 700; padding: 4px 10px;
      border-radius: 999px; background: #f1f5f9; color: var(--sub);
    }
    .badge.ok { background: var(--ok-bg); color: var(--ok); }
    .badge.warn { background: var(--warn-bg); color: var(--warn); }
    .badge.bad { background: var(--bad-bg); color: var(--bad); }

    .v-big {
      font-size: 3.1rem; font-weight: 800; letter-spacing: -0.03em;
      font-variant-numeric: tabular-nums; line-height: 1.05; margin: 6px 0;
    }
    .v-big.disconnected {
      font-size: 1.45rem; color: var(--bad); letter-spacing: 0; line-height: 1.3;
    }
    .v-unit { font-size: 1.05rem; font-weight: 600; color: var(--sub); margin-left: 4px; }
    .v-note { font-size: 0.84rem; color: var(--sub); margin-top: 8px; }

    .auth-card {
      max-width: 420px; margin: 20px auto; background: var(--surface);
      border: 1px solid var(--line); border-radius: 18px; padding: 28px;
    }
    .seg {
      display: grid; grid-template-columns: 1fr 1fr;
      background: #f1f5f9; padding: 4px; border-radius: 10px; margin-bottom: 20px;
    }
    .seg button {
      border: none; background: transparent; padding: 9px; border-radius: 8px;
      font-weight: 700; color: var(--sub); cursor: pointer;
    }
    .seg button.active { background: var(--surface); color: var(--ink); box-shadow: 0 1px 3px rgba(0,0,0,0.08); }

    table { width: 100%; border-collapse: collapse; font-size: 0.94rem; }
    th { text-align: left; padding: 12px; font-size: 0.8rem; color: var(--sub); border-bottom: 1px solid var(--line); }
    td { padding: 14px 12px; border-bottom: 1px solid var(--line); }
    tr.clickable:hover td { background: #eff6ff; cursor: pointer; }

    .hidden { display: none; }
  </style>
</head>
<body>

  <header class="topbar">
    <div class="hospital-logo" onclick="showHome()">
      <svg width="44" height="44" viewBox="0 0 48 48" fill="none" xmlns="http://www.w3.org/2000/svg">
        <rect width="48" height="48" rx="12" fill="#0B5ED7"/>
        <path d="M24 9C17.5 12 12 12.5 12 12.5V24.5C12 32.5 17.2 38.2 24 40.5C30.8 38.2 36 32.5 36 24.5V12.5C36 12.5 30.5 12 24 9Z" fill="#FFFFFF" fill-opacity="0.16"/>
        <rect x="21.5" y="14" width="5" height="20" rx="1.5" fill="#FFFFFF"/>
        <rect x="14" y="21.5" width="20" height="5" rx="1.5" fill="#FFFFFF"/>
        <path d="M13 24H18L20 19L23 29L25.5 22L27.5 24H35" stroke="#38BDF8" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <div>
        <div class="hospital-title">MedCare General Hospital</div>
        <div class="hospital-sub">Outpatient Pre-Checkup Station</div>
      </div>
    </div>

    <div class="top-right">
      <div id="docPill" class="doc-pill hidden">
        <span id="docNameLabel">Dr. --</span>
        <button class="btn-out" onclick="logoutDoctor()">Logout</button>
      </div>
      <div class="conn-badge" id="devicePill">
        <span class="dot"></span>
        <span id="deviceText">Station Disconnected</span>
      </div>
    </div>
  </header>

  <main class="wrap">

    <section id="homeView">
      <div class="welcome">
        <h1>Patient Pre-Checkup Portal</h1>
        <p>Choose an option below to record new patient vitals or view saved medical reports.</p>
      </div>

      <div class="menu-grid">
        <div class="menu-card" onclick="openNewRecording()">
          <div class="icon-circle" style="background:#dcfce7; color:#15803d;">
            <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <line x1="12" y1="5" x2="12" y2="19"></line>
              <line x1="5" y1="12" x2="19" y2="12"></line>
            </svg>
          </div>
          <h2>New Patient Recording</h2>
          <p>Measure Temperature, Pulse, ECG, Stress Level, and enter Omron Blood Pressure, then save the patient's checkup report.</p>
          <span class="role-tag" style="background:#dcfce7; color:#15803d;">Checkup Desk</span>
        </div>

        <div class="menu-card" onclick="openDoctorPortal()">
          <div class="icon-circle" style="background:#dbeafe; color:#0b5ed7;">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
              <polyline points="14 2 14 8 20 8"></polyline>
              <line x1="8" y1="13" x2="16" y2="13"></line>
              <line x1="8" y1="17" x2="16" y2="17"></line>
            </svg>
          </div>
          <h2>View a Patient Record</h2>
          <p>Sign in with a verified Doctor Gmail account to search and view patient checkup reports.</p>
          <span class="role-tag" style="background:#dbeafe; color:#0b5ed7;">Doctors Only (@gmail.com)</span>
        </div>
      </div>
    </section>

    <section id="authView" class="hidden">
      <div class="nav-bar">
        <button class="btn btn-back" onclick="showHome()">&#8592; Back to Home</button>
      </div>

      <div class="auth-card">
        <div class="seg">
          <button id="tabLogin" class="active" onclick="switchAuthTab('login')">Doctor Login</button>
          <button id="tabSignup" onclick="switchAuthTab('signup')">Doctor Sign Up</button>
        </div>

        <form id="loginForm" onsubmit="submitLogin(event)">
          <div class="field" style="margin-bottom:14px;">
            <label>Doctor Gmail Address</label>
            <input type="email" id="loginEmail" placeholder="doctor@gmail.com" required />
          </div>
          <div class="field" style="margin-bottom:18px;">
            <label>Password</label>
            <input type="password" id="loginPass" placeholder="Enter password" required />
          </div>
          <button type="submit" class="btn btn-blue" style="width:100%;">Sign In to View Records</button>
        </form>

        <form id="signupForm" class="hidden" onsubmit="submitSignup(event)">
          <div class="field" style="margin-bottom:14px;">
            <label>Doctor Full Name</label>
            <input type="text" id="signupName" placeholder="Dr. Priya Sharma" required />
          </div>
          <div class="field" style="margin-bottom:14px;">
            <label>Doctor Gmail (@gmail.com only)</label>
            <input type="email" id="signupEmail" placeholder="dr.priya@gmail.com" required />
          </div>
          <div class="field" style="margin-bottom:18px;">
            <label>Create Password</label>
            <input type="password" id="signupPass" placeholder="Minimum 6 characters" minlength="6" required />
          </div>
          <button type="submit" class="btn btn-teal" style="width:100%;">Register Doctor Account</button>
        </form>

        <div id="authMsg" style="margin-top:14px; font-size:0.88rem; font-weight:700; text-align:center;"></div>
      </div>
    </section>

    <section id="newView" class="hidden">
      <div class="nav-bar">
        <button class="btn btn-back" onclick="showHome()">&#8592; Back to Home</button>
        <div style="font-weight:700; color:var(--brand);" id="activeHeader">Active Patient: P-1001</div>
      </div>

      <div class="card-box">
        <div class="section-head">Step 1 · Patient Details</div>
        <div class="row">
          <div class="field">
            <label>Patient ID</label>
            <input type="text" id="recPatientId" value="P-1001" />
          </div>
          <div class="field">
            <label>Patient Name</label>
            <input type="text" id="recPatientName" value="Walk-In Patient" />
          </div>
          <button class="btn btn-blue" onclick="startPatientSession()">Confirm Patient</button>
        </div>
      </div>

      <div class="vitals-grid">
        <div class="vital">
          <div class="v-top">
            <span class="v-label">Body Temperature</span>
            <span class="badge" id="tempStatus">Not Reading</span>
          </div>
          <div class="v-big" id="liveTempBox"><span id="liveTemp">--</span><span class="v-unit" id="liveTempUnit">°C</span></div>
          <div class="v-note" id="maxTempNote">Peak Max: -- °C · Normal: 36.1 – 37.5 °C</div>
        </div>

        <div class="vital">
          <div class="v-top">
            <span class="v-label">Pulse Rate</span>
            <span class="badge" id="hrStatus">Place Finger</span>
          </div>
          <div class="v-big" id="liveHrBox"><span id="liveHr">--</span><span class="v-unit" id="liveHrUnit">BPM</span></div>
          <div class="v-note" id="maxHrNote">Peak Max: -- BPM · Normal: 60 – 100 beats/min</div>
        </div>

        <div class="vital">
          <div class="v-top">
            <span class="v-label">Blood Pressure</span>
            <span class="badge" id="bpStatus">Manual Entry</span>
          </div>
          <div class="v-big"><span id="liveBp">-- / --</span><span class="v-unit">mmHg</span></div>
          <div class="v-note">Enter reading from Omron HEM-8712 below</div>
        </div>

        <div class="vital">
          <div class="v-top">
            <span class="v-label">Heart Rhythm (ECG)</span>
            <span class="badge" id="ecgStatus">Pads Off</span>
          </div>
          <div class="v-big" id="liveEcg" style="font-size:2.3rem;">Not Attached</div>
          <div class="v-note" id="maxEcgNote">Peak Max: -- · Attach chest/wrist pads to record ECG</div>
        </div>

        <div class="vital">
          <div class="v-top">
            <span class="v-label">Stress Level</span>
            <span class="badge" id="gsrStatus">Ready</span>
          </div>
          <div class="v-big" id="liveStressBox"><span id="liveStress">--</span><span class="v-unit" id="liveStressUnit">%</span></div>
          <div class="v-note" id="maxStressNote">Peak Max: --% · Measured via finger straps (0%–100%)</div>
        </div>

        <div class="vital">
          <div class="v-top">
            <span class="v-label">Body Movement</span>
            <span class="badge" id="motionStatus">Checking</span>
          </div>
          <div class="v-big" id="liveMotion" style="font-size:2.3rem;">--</div>
          <div class="v-note">Patient should remain Steady during checkup</div>
        </div>
      </div>

      <div class="card-box">
        <div class="section-head">Step 2 · Omron HEM-8712 Blood Pressure & Save</div>
        <div class="row">
          <div class="field">
            <label>Systolic (Top Number)</label>
            <input type="number" id="sysInput" placeholder="120" min="50" max="260" oninput="previewManualBp()" />
          </div>
          <div class="field">
            <label>Diastolic (Bottom Number)</label>
            <input type="number" id="diaInput" placeholder="80" min="30" max="160" oninput="previewManualBp()" />
          </div>
          <button class="btn btn-teal" onclick="saveFullRecord()">Save Patient Checkup</button>
        </div>
        <div id="saveMsg" style="margin-top:12px; font-weight:700;"></div>
      </div>
    </section>

    <section id="recordsView" class="hidden">
      <div class="nav-bar">
        <button class="btn btn-back" onclick="showHome()">&#8592; Back to Home</button>
        <input type="text" id="searchId" placeholder="Search by Patient ID or Name..." oninput="filterRecords()" style="max-width:290px;" />
      </div>

      <div id="selectedReport" class="card-box hidden" style="border-left: 6px solid var(--brand);">
        <div class="section-head" id="repTitle">Patient Checkup Report</div>
        <div class="vitals-grid" id="repGrid" style="margin-bottom:0;"></div>
      </div>

      <div class="card-box">
        <div class="section-head">Saved Patient Records (Click any patient to view full report)</div>
        <table>
          <thead>
            <tr>
              <th>Patient ID</th>
              <th>Name</th>
              <th>Temperature</th>
              <th>Pulse Rate</th>
              <th>Blood Pressure</th>
              <th>ECG</th>
              <th>Stress</th>
              <th>Date & Time</th>
            </tr>
          </thead>
          <tbody id="savedTableBody">
            <tr><td colspan="8" style="color:var(--sub);">No patient records saved yet.</td></tr>
          </tbody>
        </table>
      </div>
    </section>

  </main>

  <script>
    const SENSOR_NOT_CONNECTED = "Sensor not connected";
    let currentDoctor = null;
    let allSavedRecords = [];
    let latestEcgText = SENSOR_NOT_CONNECTED;
    let latestStressVal = SENSOR_NOT_CONNECTED;
    let latestStability = SENSOR_NOT_CONNECTED;
    let latestMaxVitals = {};

    function isDisconnected(val) {
      return val === SENSOR_NOT_CONNECTED || val === null || val === undefined || val === "";
    }

    function hideAll() {
      ["homeView", "authView", "newView", "recordsView"].forEach(id =>
        document.getElementById(id).classList.add("hidden")
      );
    }
    function showHome() { hideAll(); document.getElementById("homeView").classList.remove("hidden"); }
    function openNewRecording() { hideAll(); document.getElementById("newView").classList.remove("hidden"); }

    async function openDoctorPortal() {
      const res = await fetch("/api/me");
      const data = await res.json();
      if (data.logged_in) {
        currentDoctor = data.doctor;
        updateDocPill();
        hideAll();
        document.getElementById("recordsView").classList.remove("hidden");
        await loadSavedRecords();
      } else {
        hideAll();
        document.getElementById("authView").classList.remove("hidden");
      }
    }

    function switchAuthTab(mode) {
      document.getElementById("authMsg").textContent = "";
      document.getElementById("tabLogin").classList.toggle("active", mode === "login");
      document.getElementById("tabSignup").classList.toggle("active", mode === "signup");
      document.getElementById("loginForm").classList.toggle("hidden", mode !== "login");
      document.getElementById("signupForm").classList.toggle("hidden", mode !== "signup");
    }

    async function submitSignup(e) {
      e.preventDefault();
      const res = await fetch("/api/signup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          doctor_name: document.getElementById("signupName").value.trim(),
          email: document.getElementById("signupEmail").value.trim(),
          password: document.getElementById("signupPass").value
        })
      });
      const data = await res.json();
      if (res.ok) { currentDoctor = data.doctor; updateDocPill(); openDoctorPortal(); }
      else { document.getElementById("authMsg").innerHTML = `<span style="color:var(--bad);">${data.error}</span>`; }
    }

    async function submitLogin(e) {
      e.preventDefault();
      const res = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: document.getElementById("loginEmail").value.trim(),
          password: document.getElementById("loginPass").value
        })
      });
      const data = await res.json();
      if (res.ok) { currentDoctor = data.doctor; updateDocPill(); openDoctorPortal(); }
      else { document.getElementById("authMsg").innerHTML = `<span style="color:var(--bad);">${data.error}</span>`; }
    }

    async function logoutDoctor() {
      await fetch("/api/logout", { method: "POST" });
      currentDoctor = null;
      document.getElementById("docPill").classList.add("hidden");
      showHome();
    }

    function updateDocPill() {
      if (!currentDoctor) return;
      document.getElementById("docPill").classList.remove("hidden");
      document.getElementById("docNameLabel").textContent = currentDoctor.doctor_name;
    }

    function setBadge(id, text, cls) {
      const el = document.getElementById(id);
      el.textContent = text;
      el.className = "badge" + (cls ? " " + cls : "");
    }

    function setMetricValue(boxId, valId, unitId, value, unitText) {
      const box = document.getElementById(boxId);
      const valEl = document.getElementById(valId);
      const unitEl = document.getElementById(unitId);
      if (value === SENSOR_NOT_CONNECTED) {
        box.classList.add("disconnected");
        valEl.textContent = SENSOR_NOT_CONNECTED;
        if (unitEl) unitEl.style.display = "none";
      } else {
        box.classList.remove("disconnected");
        valEl.textContent = value;
        if (unitEl) {
          unitEl.style.display = "";
          unitEl.textContent = unitText;
        }
      }
    }

    function previewManualBp() {
      const sys = document.getElementById("sysInput").value;
      const dia = document.getElementById("diaInput").value;
      if (sys && dia) {
        document.getElementById("liveBp").textContent = `${sys} / ${dia}`;
        setBadge("bpStatus", "Entered", "ok");
      } else {
        document.getElementById("liveBp").textContent = "-- / --";
        setBadge("bpStatus", "Manual Entry", "");
      }
    }

    async function startPatientSession() {
      const pid = document.getElementById("recPatientId").value.trim() || "P-1001";
      const pname = document.getElementById("recPatientName").value.trim() || "Walk-In Patient";
      await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ patient_id: pid, patient_name: pname })
      });
      document.getElementById("activeHeader").textContent = `Active Patient: ${pname} (${pid})`;
      document.getElementById("saveMsg").innerHTML = `<span style="color:var(--ok);">Ready to record ${pname} (${pid}).</span>`;
    }

    async function saveFullRecord() {
      const pid = document.getElementById("recPatientId").value.trim() || "P-1001";
      const pname = document.getElementById("recPatientName").value.trim() || "Walk-In Patient";
      const sys = document.getElementById("sysInput").value;
      const dia = document.getElementById("diaInput").value;

      const res = await fetch("/api/save_record", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          patient_id: pid,
          patient_name: pname,
          bp_sys: sys ? parseInt(sys, 10) : null,
          bp_dia: dia ? parseInt(dia, 10) : null,
          ecg_status: latestEcgText,
          stress_pct: latestStressVal,
          stability: latestStability
        })
      });
      if (res.ok) {
        document.getElementById("saveMsg").innerHTML =
          `<span style="color:var(--ok);">Saved ${pname} (${pid}) to Hospital Records!</span>`;
      }
    }

    async function pollLive() {
      try {
        const res = await fetch("/api/live");
        const data = await res.json();

        const pill = document.getElementById("devicePill");
        const txt = document.getElementById("deviceText");
        pill.classList.toggle("online", data.device_connected);
        txt.textContent = data.device_connected ? "Station Connected" : "Station Disconnected";

        const v = data.live || {};
        const m = data.max || {};
        latestMaxVitals = m;

        document.getElementById("maxTempNote").textContent =
          `Peak Max: ${m.temp_c !== null && m.temp_c !== undefined ? m.temp_c + " °C" : "-- °C"} · Normal: 36.1 – 37.5 °C`;
        document.getElementById("maxHrNote").textContent =
          `Peak Max: ${m.heart_rate !== null && m.heart_rate !== undefined ? m.heart_rate + " BPM" : "-- BPM"} · Normal: 60 – 100 beats/min`;
        document.getElementById("maxEcgNote").textContent =
          `Peak Max: ${m.ecg_value !== null && m.ecg_value !== undefined ? m.ecg_value : "--"} · Attach chest/wrist pads to record ECG`;
        document.getElementById("maxStressNote").textContent =
          `Peak Max: ${m.stress_pct !== null && m.stress_pct !== undefined ? m.stress_pct + "%" : "--%"} · Measured via finger straps (0%–100%)`;

        if (!data.device_connected) return;

        // Temperature (MLX90614)
        if (v.temp_c === SENSOR_NOT_CONNECTED) {
          setMetricValue("liveTempBox", "liveTemp", "liveTempUnit", SENSOR_NOT_CONNECTED, "°C");
          setBadge("tempStatus", "Disconnected", "bad");
        } else if (v.temp_c !== undefined && v.temp_c !== null) {
          const tNum = Number(v.temp_c);
          setMetricValue("liveTempBox", "liveTemp", "liveTempUnit", tNum.toFixed(1), "°C");
          if (tNum < 36.1) setBadge("tempStatus", "Low Temp", "warn");
          else if (tNum <= 37.5) setBadge("tempStatus", "Normal", "ok");
          else setBadge("tempStatus", "Fever / High", "bad");
        }

        // Pulse (HW-605)
        if (v.heart_rate === SENSOR_NOT_CONNECTED) {
          setMetricValue("liveHrBox", "liveHr", "liveHrUnit", SENSOR_NOT_CONNECTED, "BPM");
          setBadge("hrStatus", "Disconnected", "bad");
        } else if (v.heart_rate === "--" || v.heart_rate === undefined || v.heart_rate === null) {
          setMetricValue("liveHrBox", "liveHr", "liveHrUnit", "--", "BPM");
          setBadge("hrStatus", (!v.ir_raw || Number(v.ir_raw) <= 50000) ? "Place Finger on Sensor" : "Calculating BPM", "warn");
        } else {
          const hrNum = Number(v.heart_rate);
          setMetricValue("liveHrBox", "liveHr", "liveHrUnit", hrNum, "BPM");
          if (hrNum >= 60 && hrNum <= 100) setBadge("hrStatus", "Normal", "ok");
          else setBadge("hrStatus", "Abnormal", "bad");
        }

        // ECG (AD8232)
        const ecgEl = document.getElementById("liveEcg");
        if (v.ecg_value === SENSOR_NOT_CONNECTED || v.ecg_leads_off === true) {
          latestEcgText = SENSOR_NOT_CONNECTED;
          ecgEl.textContent = SENSOR_NOT_CONNECTED;
          ecgEl.classList.add("disconnected");
          setBadge("ecgStatus", "Disconnected / Off", "bad");
        } else if (v.ecg_value !== undefined && v.ecg_value !== null) {
          latestEcgText = "Active (" + v.ecg_value + ")";
          ecgEl.textContent = "Recording";
          ecgEl.classList.remove("disconnected");
          setBadge("ecgStatus", "Pads Attached", "ok");
        }

        // Stress / GSR
        if (v.gsr_raw === SENSOR_NOT_CONNECTED) {
          latestStressVal = SENSOR_NOT_CONNECTED;
          setMetricValue("liveStressBox", "liveStress", "liveStressUnit", SENSOR_NOT_CONNECTED, "%");
          setBadge("gsrStatus", "Disconnected", "bad");
        } else if (v.gsr_raw !== undefined && v.gsr_raw !== null) {
          const pct = Math.min(100, Math.max(0, Math.round((Number(v.gsr_raw) / 4095) * 100)));
          latestStressVal = pct;
          setMetricValue("liveStressBox", "liveStress", "liveStressUnit", pct, "%");
          if (pct < 40) setBadge("gsrStatus", "Calm", "ok");
          else if (pct < 70) setBadge("gsrStatus", "Moderate", "warn");
          else setBadge("gsrStatus", "Elevated", "bad");
        }

        // Motion (MPU6050)
        const motEl = document.getElementById("liveMotion");
        if (v.patient_moving === SENSOR_NOT_CONNECTED) {
          latestStability = SENSOR_NOT_CONNECTED;
          motEl.textContent = SENSOR_NOT_CONNECTED;
          motEl.classList.add("disconnected");
          setBadge("motionStatus", "Disconnected", "bad");
        } else if (v.patient_moving === true) {
          latestStability = "Moving";
          motEl.textContent = "Moving";
          motEl.classList.remove("disconnected");
          setBadge("motionStatus", "Please Hold Still", "bad");
        } else if (v.patient_moving === false) {
          latestStability = "Steady";
          motEl.textContent = "Steady";
          motEl.classList.remove("disconnected");
          setBadge("motionStatus", "Good Posture", "ok");
        }
      } catch (e) {
        document.getElementById("devicePill").classList.remove("online");
        document.getElementById("deviceText").textContent = "Server Offline";
      }
    }

    async function loadSavedRecords() {
      const res = await fetch("/api/records");
      if (!res.ok) { openDoctorPortal(); return; }
      allSavedRecords = await res.json();
      renderRecordsTable(allSavedRecords);
    }

    function filterRecords() {
      const q = document.getElementById("searchId").value.trim().toLowerCase();
      renderRecordsTable(allSavedRecords.filter(r =>
        r.patient_id.toLowerCase().includes(q) || (r.patient_name || "").toLowerCase().includes(q)
      ));
    }

    function fmtCell(val, suffix) {
      if (isDisconnected(val)) return `<span style="color:var(--bad); font-weight:700;">${SENSOR_NOT_CONNECTED}</span>`;
      return `${val}${suffix || ""}`;
    }

    function renderRecordsTable(rows) {
      const tbody = document.getElementById("savedTableBody");
      if (rows.length === 0) {
        tbody.innerHTML = `<tr><td colspan="8" style="color:var(--sub);">No records found.</td></tr>`;
        return;
      }
      tbody.innerHTML = rows.map(r => `
        <tr class="clickable" onclick="viewSingleReport('${r.patient_id}')">
          <td><strong>${r.patient_id}</strong></td>
          <td>${r.patient_name || "--"}</td>
          <td>${fmtCell(r.temp_c, " °C")}</td>
          <td>${fmtCell(r.heart_rate, " BPM")}</td>
          <td>${(r.bp_sys && r.bp_dia) ? r.bp_sys + "/" + r.bp_dia + " mmHg" : "--"}</td>
          <td>${fmtCell(r.ecg_status, "")}</td>
          <td>${fmtCell(r.stress_pct, "%")}</td>
          <td style="color:var(--sub);">${r.updated_at ?? "--"}</td>
        </tr>
      `).join("");
    }

    function viewSingleReport(pid) {
      const r = allSavedRecords.find(item => item.patient_id === pid);
      if (!r) return;
      const box = document.getElementById("selectedReport");
      box.classList.remove("hidden");
      document.getElementById("repTitle").textContent =
        `Patient Report: ${r.patient_name} (${r.patient_id}) · Recorded ${r.updated_at}`;

      document.getElementById("repGrid").innerHTML = `
        <div class="vital"><div class="v-label">Body Temperature</div><div class="v-big ${isDisconnected(r.temp_c) ? 'disconnected' : ''}">${isDisconnected(r.temp_c) ? SENSOR_NOT_CONNECTED : r.temp_c + '<span class="v-unit">°C</span>'}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.temp_c ?? "--"} °C</div></div>
        <div class="vital"><div class="v-label">Pulse Rate</div><div class="v-big ${isDisconnected(r.heart_rate) ? 'disconnected' : ''}">${isDisconnected(r.heart_rate) ? SENSOR_NOT_CONNECTED : r.heart_rate + '<span class="v-unit">BPM</span>'}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.heart_rate ?? "--"} BPM</div></div>
        <div class="vital"><div class="v-label">Blood Pressure</div><div class="v-big">${(r.bp_sys && r.bp_dia) ? r.bp_sys + "/" + r.bp_dia : "--/--"}<span class="v-unit">mmHg</span></div><div class="v-note">Omron HEM-8712 Entry</div></div>
        <div class="vital"><div class="v-label">Heart Rhythm (ECG)</div><div class="v-big ${isDisconnected(r.ecg_status) ? 'disconnected' : ''}" style="${isDisconnected(r.ecg_status) ? '' : 'font-size:2.1rem;'}">${r.ecg_status || SENSOR_NOT_CONNECTED}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.ecg_value ?? "--"}</div></div>
        <div class="vital"><div class="v-label">Stress Level</div><div class="v-big ${isDisconnected(r.stress_pct) ? 'disconnected' : ''}">${isDisconnected(r.stress_pct) ? SENSOR_NOT_CONNECTED : r.stress_pct + '<span class="v-unit">%</span>'}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.stress_pct ?? "--"}%</div></div>
        <div class="vital"><div class="v-label">Body Movement</div><div class="v-big ${isDisconnected(r.stability) ? 'disconnected' : ''}" style="${isDisconnected(r.stability) ? '' : 'font-size:2.1rem;'}">${r.stability || SENSOR_NOT_CONNECTED}</div><div class="v-note">MPU6050 Posture Check</div></div>
      `;
      box.scrollIntoView({ behavior: "smooth" });
    }

    (async () => {
      const res = await fetch("/api/me");
      const data = await res.json();
      if (data.logged_in) { currentDoctor = data.doctor; updateDocPill(); }
    })();

    setInterval(pollLive, 2000);
    pollLive();
  </script>
</body>
</html>
"""


@app.route("/")
def home():
    return render_template_string(HTML_APP)


@app.route("/api/signup", methods=["POST"])
def doctor_signup():
    data = request.get_json(force=True)
    name = data.get("doctor_name", "").strip()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    if not name or not email or not password:
        return jsonify({"error": "All fields are required."}), 400
    if not is_valid_gmail(email):
        return jsonify({"error": "Doctors only: please use a @gmail.com address."}), 400

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT email FROM doctors WHERE email = ?", (email,))
    if c.fetchone():
        conn.close()
        return jsonify({"error": "Gmail already registered. Please log in."}), 400

    c.execute(
        "INSERT INTO doctors (email, doctor_name, password_hash, created_at) VALUES (?, ?, ?, ?)",
        (email, name, generate_password_hash(password), datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    )
    conn.commit()
    conn.close()

    session["doctor"] = {"email": email, "doctor_name": name}
    return jsonify({"status": "ok", "doctor": session["doctor"]}), 200


@app.route("/api/login", methods=["POST"])
def doctor_login():
    data = request.get_json(force=True)
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    if not is_valid_gmail(email):
        return jsonify({"error": "Only @gmail.com doctor accounts are allowed."}), 400

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT email, doctor_name, password_hash FROM doctors WHERE email = ?", (email,))
    row = c.fetchone()
    conn.close()

    if not row or not check_password_hash(row[2], password):
        return jsonify({"error": "Invalid Gmail or password."}), 401

    session["doctor"] = {"email": row[0], "doctor_name": row[1]}
    return jsonify({"status": "ok", "doctor": session["doctor"]}), 200


@app.route("/api/logout", methods=["POST"])
def doctor_logout():
    session.pop("doctor", None)
    return jsonify({"status": "ok"}), 200


@app.route("/api/me", methods=["GET"])
def who_am_i():
    if "doctor" in session:
        return jsonify({"logged_in": True, "doctor": session["doctor"]}), 200
    return jsonify({"logged_in": False}), 200


@app.route("/api/session", methods=["POST"])
def set_session():
    data = request.get_json(force=True)
    active_session["patient_id"] = data.get("patient_id", "P-1001")
    active_session["patient_name"] = data.get("patient_name", "Walk-In Patient")
    return jsonify({"status": "ok"}), 200


@app.route("/api/vitals", methods=["POST", "OPTIONS"])
@app.route("/vitals", methods=["POST", "OPTIONS"])
def receive_vitals():
    if request.method == "OPTIONS":
        resp = make_response("", 204)
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        return resp

    global last_esp32_heartbeat
    last_esp32_heartbeat = time.time()
    payload = request.get_json(silent=True) or {}

    norm_temp = normalize_sensor_field(payload.get("temp_c"))
    if is_num(norm_temp):
        norm_temp = round(float(norm_temp), 1)

    norm_ecg = normalize_sensor_field(payload.get("ecg_value"))
    if is_num(norm_ecg):
        norm_ecg = int(norm_ecg)

    norm_gsr = normalize_sensor_field(payload.get("gsr_raw"))
    if is_num(norm_gsr):
        norm_gsr = int(norm_gsr)

    norm_moving = normalize_sensor_field(payload.get("patient_moving"))
    if isinstance(norm_moving, str) and norm_moving.lower() in ("true", "false"):
        norm_moving = norm_moving.lower() == "true"

    live_data = {
        "temp_c": norm_temp,
        "heart_rate": compute_heart_rate(payload),
        "ir_raw": payload.get("ir_raw", 0),
        "ecg_value": norm_ecg,
        "ecg_leads_off": bool(payload.get("ecg_leads_off", True)),
        "gsr_raw": norm_gsr,
        "patient_moving": norm_moving,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    active_session["live"] = live_data
    update_max_vitals(live_data)

    print(f"[ESP32 VITALS @ {live_data['updated_at']}]")
    for k, v in live_data.items():
        if k != "updated_at":
            print(f"  {k}: {v}")

    return jsonify({"status": "ok", "live": live_data, "max": max_vitals}), 200


@app.route("/api/live", methods=["GET"])
def get_live():
    connected = (time.time() - last_esp32_heartbeat) <= 10 if last_esp32_heartbeat > 0 else False
    return jsonify({
        "device_connected": connected,
        "session": active_session,
        "live": active_session["live"],
        "max": max_vitals
    }), 200


@app.route("/api/save_record", methods=["POST"])
def save_record():
    data = request.get_json(force=True)
    pid = data.get("patient_id", active_session["patient_id"])
    pname = data.get("patient_name", active_session["patient_name"])
    v = active_session["live"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        INSERT OR REPLACE INTO records
        (patient_id, patient_name, temp_c, heart_rate, bp_sys, bp_dia, ecg_status, stress_pct, stability, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        pid,
        pname,
        normalize_sensor_field(v.get("temp_c")),
        normalize_sensor_field(v.get("heart_rate")),
        data.get("bp_sys"),
        data.get("bp_dia"),
        normalize_sensor_field(data.get("ecg_status", SENSOR_NOT_CONNECTED)),
        normalize_sensor_field(data.get("stress_pct")),
        normalize_sensor_field(data.get("stability", SENSOR_NOT_CONNECTED)),
        now_str
    ))
    conn.commit()
    conn.close()
    return jsonify({"status": "saved", "patient_id": pid}), 200


@app.route("/api/records", methods=["GET"])
def list_records():
    if "doctor" not in session:
        return jsonify({"error": "Doctor login required"}), 401
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM records ORDER BY updated_at DESC")
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return jsonify(rows), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True, use_reloader=False)
