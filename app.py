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
HEARTBEAT_TIMEOUT_SEC = 10
last_esp32_heartbeat = 0.0

max_vitals = {
    "temp_c": None,
    "heart_rate": None,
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


def parse_number(val):
    if is_num(val):
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in ("n/a", "not found", "sensor not connected", "--", "none", "null"):
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def parse_bool_or_disconnected(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        s = val.strip().lower()
        if s == "true":
            return True
        if s == "false":
            return False
    return SENSOR_NOT_CONNECTED


def no_store_json(payload, status=200):
    resp = make_response(jsonify(payload), status)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


def update_max_vitals(live_data):
    t = live_data.get("temp_c")
    if is_num(t) and 15.0 <= float(t) <= 45.0:
        t_round = round(float(t), 1)
        if max_vitals["temp_c"] is None or t_round > max_vitals["temp_c"]:
            max_vitals["temp_c"] = t_round

    hr = live_data.get("heart_rate")
    if is_num(hr) and 45 <= int(hr) <= 180:
        hr_int = int(hr)
        if max_vitals["heart_rate"] is None or hr_int > max_vitals["heart_rate"]:
            max_vitals["heart_rate"] = hr_int

    stress = live_data.get("stress_pct")
    if is_num(stress) and 0 <= int(stress) <= 100:
        s_int = int(stress)
        if max_vitals["stress_pct"] is None or s_int > max_vitals["stress_pct"]:
            max_vitals["stress_pct"] = s_int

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
    .hospital-logo { display: flex; align-items: center; gap: 14px; cursor: pointer; }
    .hospital-title { font-size: 1.22rem; font-weight: 800; color: var(--ink); letter-spacing: -0.02em; line-height: 1.15; }
    .hospital-sub { font-size: 0.78rem; font-weight: 600; color: var(--teal); text-transform: uppercase; letter-spacing: 0.05em; }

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

    .menu-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 24px; max-width: 820px; margin: 0 auto; }
    .menu-card {
      background: var(--surface); border: 1px solid var(--line);
      border-radius: 18px; padding: 34px 28px; cursor: pointer;
      transition: 0.18s ease; box-shadow: 0 4px 16px rgba(15, 23, 42, 0.04);
    }
    .menu-card:hover { border-color: var(--brand); transform: translateY(-3px); box-shadow: 0 12px 26px rgba(11, 94, 215, 0.09); }
    .icon-circle { width: 54px; height: 54px; border-radius: 14px; display: flex; align-items: center; justify-content: center; margin-bottom: 18px; }
    .menu-card h2 { margin: 0 0 8px; font-size: 1.3rem; }
    .menu-card p { margin: 0 0 18px; color: var(--sub); font-size: 0.94rem; line-height: 1.5; }
    .role-tag { display: inline-block; font-size: 0.78rem; font-weight: 700; padding: 5px 12px; border-radius: 999px; background: #f1f5f9; color: var(--sub); }

    .nav-bar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; flex-wrap: wrap; gap: 10px; }
    .btn { border: none; border-radius: 10px; padding: 11px 20px; font-size: 0.92rem; font-weight: 700; cursor: pointer; }
    .btn-back { background: #e2e8f0; color: var(--ink); }
    .btn-blue { background: var(--brand); color: #fff; }
    .btn-blue:hover { background: var(--brand-dark); }
    .btn-teal { background: var(--teal); color: #fff; font-size: 1rem; padding: 13px 26px; }
    .btn-teal:hover { background: #0f766e; }
    .btn-out { background: var(--bad-bg); color: var(--bad); padding: 4px 10px; font-size: 0.76rem; border-radius: 999px; }

    .card-box { background: var(--surface); border: 1px solid var(--line); border-radius: 16px; padding: 22px 24px; margin-bottom: 20px; }
    .section-head { font-size: 0.85rem; font-weight: 800; color: var(--brand); text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 14px; }
    .row { display: flex; gap: 14px; flex-wrap: wrap; align-items: flex-end; }
    .field { display: flex; flex-direction: column; gap: 6px; flex: 1; min-width: 170px; }
    label { font-size: 0.84rem; font-weight: 700; color: var(--sub); }
    input { width: 100%; padding: 11px 14px; border-radius: 10px; border: 1px solid var(--line); background: #f8fafc; font-size: 1rem; color: var(--ink); }
    input:focus { outline: none; border-color: var(--brand); background: #fff; }

    .vitals-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 18px; margin-bottom: 20px; }
    .vital { background: var(--surface); border: 1px solid var(--line); border-radius: 16px; padding: 22px 24px; }
    .v-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
    .v-label { font-size: 0.95rem; font-weight: 700; color: var(--ink); }
    .badge { font-size: 0.78rem; font-weight: 700; padding: 4px 10px; border-radius: 999px; background: #f1f5f9; color: var(--sub); }
    .badge.ok { background: var(--ok-bg); color: var(--ok); }
    .badge.warn { background: var(--warn-bg); color: var(--warn); }
    .badge.bad { background: var(--bad-bg); color: var(--bad); }

    .v-big { font-size: 3.1rem; font-weight: 800; letter-spacing: -0.03em; font-variant-numeric: tabular-nums; line-height: 1.05; margin: 6px 0; }
    .v-big.disconnected { font-size: 1.45rem; color: var(--bad); letter-spacing: 0; line-height: 1.3; }
    .v-unit { font-size: 1.05rem; font-weight: 600; color: var(--sub); margin-left: 4px; }
    .v-note { font-size: 0.84rem; color: var(--sub); margin-top: 8px; }

    .auth-card { max-width: 420px; margin: 20px auto; background: var(--surface); border: 1px solid var(--line); border-radius: 18px; padding: 28px; }
    .seg { display: grid; grid-template-columns: 1fr 1fr; background: #f1f5f9; padding: 4px; border-radius: 10px; margin-bottom: 20px; }
    .seg button { border: none; background: transparent; padding: 9px; border-radius: 8px; font-weight: 700; color: var(--sub); cursor: pointer; }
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
          <p>Measure Temperature, Pulse, Stress Level, and enter Omron Blood Pressure, then save the patient's checkup report.</p>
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
      <div class="nav-bar"><button class="btn btn-back" onclick="showHome()">&#8592; Back to Home</button></div>
      <div class="auth-card">
        <div class="seg">
          <button id="tabLogin" class="active" onclick="switchAuthTab('login')">Doctor Login</button>
          <button id="tabSignup" onclick="switchAuthTab('signup')">Doctor Sign Up</button>
        </div>
        <form id="loginForm" onsubmit="submitLogin(event)">
          <div class="field" style="margin-bottom:14px;"><label>Doctor Gmail Address</label><input type="email" id="loginEmail" placeholder="doctor@gmail.com" required /></div>
          <div class="field" style="margin-bottom:18px;"><label>Password</label><input type="password" id="loginPass" placeholder="Enter password" required /></div>
          <button type="submit" class="btn btn-blue" style="width:100%;">Sign In to View Records</button>
        </form>
        <form id="signupForm" class="hidden" onsubmit="submitSignup(event)">
          <div class="field" style="margin-bottom:14px;"><label>Doctor Full Name</label><input type="text" id="signupName" placeholder="Dr. Priya Sharma" required /></div>
          <div class="field" style="margin-bottom:14px;"><label>Doctor Gmail (@gmail.com only)</label><input type="email" id="signupEmail" placeholder="dr.priya@gmail.com" required /></div>
          <div class="field" style="margin-bottom:18px;"><label>Create Password</label><input type="password" id="signupPass" placeholder="Minimum 6 characters" minlength="6" required /></div>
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
          <div class="field"><label>Patient ID</label><input type="text" id="recPatientId" value="P-1001" /></div>
          <div class="field"><label>Patient Name</label><input type="text" id="recPatientName" value="Walk-In Patient" /></div>
          <button class="btn btn-blue" onclick="startPatientSession()">Confirm Patient</button>
        </div>
      </div>

      <div class="vitals-grid">
        <div class="vital">
          <div class="v-top"><span class="v-label">Body Temperature</span><span class="badge" id="tempStatus">Not Reading</span></div>
          <div class="v-big" id="liveTempBox"><span id="liveTemp">--</span><span class="v-unit" id="liveTempUnit">°C</span></div>
          <div class="v-note" id="maxTempNote">Peak Max: -- °C · Normal: 36.1 – 37.5 °C</div>
        </div>

        <div class="vital">
          <div class="v-top"><span class="v-label">Pulse Rate (HW-605)</span><span class="badge" id="hrStatus">Place Finger</span></div>
          <div class="v-big" id="liveHrBox"><span id="liveHr">--</span><span class="v-unit" id="liveHrUnit">BPM</span></div>
          <div class="v-note" id="maxHrNote">Peak Max: -- BPM · IR: --</div>
        </div>

        <div class="vital">
          <div class="v-top"><span class="v-label">Blood Pressure</span><span class="badge" id="bpStatus">Manual Entry</span></div>
          <div class="v-big"><span id="liveBp">-- / --</span><span class="v-unit">mmHg</span></div>
          <div class="v-note">Enter reading from Omron HEM-8712 below</div>
        </div>

        <div class="vital">
          <div class="v-top"><span class="v-label">Stress Level (GSR)</span><span class="badge" id="gsrStatus">Ready</span></div>
          <div class="v-big" id="liveStressBox"><span id="liveStress">--</span><span class="v-unit" id="liveStressUnit">%</span></div>
          <div class="v-note" id="maxStressNote">Peak Max: --% · ADC: --</div>
        </div>

        <div class="vital">
          <div class="v-top"><span class="v-label">Body Movement</span><span class="badge" id="motionStatus">Checking</span></div>
          <div class="v-big" id="liveMotion" style="font-size:2.3rem;">--</div>
          <div class="v-note">Patient should remain Steady during checkup</div>
        </div>
      </div>

      <div class="card-box">
        <div class="section-head">Step 2 · Omron HEM-8712 Blood Pressure & Save</div>
        <div class="row">
          <div class="field"><label>Systolic (Top Number)</label><input type="number" id="sysInput" placeholder="120" min="50" max="260" oninput="previewManualBp()" /></div>
          <div class="field"><label>Diastolic (Bottom Number)</label><input type="number" id="diaInput" placeholder="80" min="30" max="160" oninput="previewManualBp()" /></div>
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
              <th>Patient ID</th><th>Name</th><th>Temperature</th><th>Pulse Rate</th>
              <th>Blood Pressure</th><th>Stress</th><th>Date & Time</th>
            </tr>
          </thead>
          <tbody id="savedTableBody"><tr><td colspan="7" style="color:var(--sub);">No patient records saved yet.</td></tr></tbody>
        </table>
      </div>
    </section>

  </main>

  <script>
    const SENSOR_NOT_CONNECTED = "Sensor not connected";
    let currentDoctor = null;
    let allSavedRecords = [];
    let latestStressVal = SENSOR_NOT_CONNECTED;
    let latestStability = SENSOR_NOT_CONNECTED;
    let latestMaxVitals = {};

    function isDisconnected(val) {
      return val === SENSOR_NOT_CONNECTED || val === null || val === undefined || val === "";
    }
    function hideAll() { ["homeView", "authView", "newView", "recordsView"].forEach(id => document.getElementById(id).classList.add("hidden")); }
    function showHome() { hideAll(); document.getElementById("homeView").classList.remove("hidden"); }
    function openNewRecording() { hideAll(); document.getElementById("newView").classList.remove("hidden"); }

    async function openDoctorPortal() {
      const res = await fetch("/api/me", { cache: "no-store" });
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
        method: "POST", headers: { "Content-Type": "application/json" },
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
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: document.getElementById("loginEmail").value.trim(), password: document.getElementById("loginPass").value })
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
        if (unitEl) { unitEl.style.display = ""; unitEl.textContent = unitText; }
      }
    }

    function previewManualBp() {
      const sys = document.getElementById("sysInput").value;
      const dia = document.getElementById("diaInput").value;
      if (sys && dia) { document.getElementById("liveBp").textContent = `${sys} / ${dia}`; setBadge("bpStatus", "Entered", "ok"); }
      else { document.getElementById("liveBp").textContent = "-- / --"; setBadge("bpStatus", "Manual Entry", ""); }
    }

    async function startPatientSession() {
      const pid = document.getElementById("recPatientId").value.trim() || "P-1001";
      const pname = document.getElementById("recPatientName").value.trim() || "Walk-In Patient";
      await fetch("/api/session", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ patient_id: pid, patient_name: pname }) });
      document.getElementById("activeHeader").textContent = `Active Patient: ${pname} (${pid})`;
      document.getElementById("saveMsg").innerHTML = `<span style="color:var(--ok);">Ready to record ${pname} (${pid}).</span>`;
    }

    async function saveFullRecord() {
      const pid = document.getElementById("recPatientId").value.trim() || "P-1001";
      const pname = document.getElementById("recPatientName").value.trim() || "Walk-In Patient";
      const sys = document.getElementById("sysInput").value;
      const dia = document.getElementById("diaInput").value;

      const res = await fetch("/api/save_record", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          patient_id: pid, patient_name: pname,
          bp_sys: sys ? parseInt(sys, 10) : null,
          bp_dia: dia ? parseInt(dia, 10) : null,
          stress_pct: latestStressVal,
          stability: latestStability
        })
      });
      if (res.ok) {
        document.getElementById("saveMsg").innerHTML = `<span style="color:var(--ok);">Saved ${pname} (${pid}) to Hospital Records!</span>`;
      }
    }

    function resetLiveCardsDisconnected() {
      setMetricValue("liveTempBox", "liveTemp", "liveTempUnit", SENSOR_NOT_CONNECTED, "°C");
      setBadge("tempStatus", "Disconnected", "bad");
      setMetricValue("liveHrBox", "liveHr", "liveHrUnit", SENSOR_NOT_CONNECTED, "BPM");
      setBadge("hrStatus", "Disconnected", "bad");
      setMetricValue("liveStressBox", "liveStress", "liveStressUnit", SENSOR_NOT_CONNECTED, "%");
      setBadge("gsrStatus", "Disconnected", "bad");
      const motEl = document.getElementById("liveMotion");
      motEl.textContent = SENSOR_NOT_CONNECTED;
      motEl.classList.add("disconnected");
      setBadge("motionStatus", "Disconnected", "bad");
      latestStressVal = SENSOR_NOT_CONNECTED;
      latestStability = SENSOR_NOT_CONNECTED;
    }

    async function pollLive() {
      try {
        const res = await fetch("/api/live", { cache: "no-store" });
        const data = await res.json();

        const pill = document.getElementById("devicePill");
        const txt = document.getElementById("deviceText");
        pill.classList.toggle("online", data.device_connected);
        txt.textContent = data.device_connected ? "Station Connected" : "Station Disconnected";

        const m = data.max || {};
        latestMaxVitals = m;
        const v = data.live || {};

        const irLabel = (typeof v.ir_raw === "number") ? v.ir_raw : "--";
        const gsrLabel = (typeof v.gsr_raw === "number") ? v.gsr_raw : "--";

        document.getElementById("maxTempNote").textContent = `Peak Max: ${m.temp_c ?? "--"} °C · Normal: 36.1 – 37.5 °C`;
        document.getElementById("maxHrNote").textContent = `Peak Max: ${m.heart_rate ?? "--"} BPM · IR: ${irLabel}`;
        document.getElementById("maxStressNote").textContent = `Peak Max: ${m.stress_pct ?? "--"}% · ADC: ${gsrLabel}`;

        if (!data.device_connected) {
          resetLiveCardsDisconnected();
          return;
        }

        if (v.temp_c === SENSOR_NOT_CONNECTED || typeof v.temp_c !== "number") {
          setMetricValue("liveTempBox", "liveTemp", "liveTempUnit", SENSOR_NOT_CONNECTED, "°C");
          setBadge("tempStatus", "Disconnected", "bad");
        } else {
          const tNum = Number(v.temp_c);
          setMetricValue("liveTempBox", "liveTemp", "liveTempUnit", tNum.toFixed(1), "°C");
          if (tNum < 36.1) setBadge("tempStatus", "Low Temp", "warn");
          else if (tNum <= 37.5) setBadge("tempStatus", "Normal", "ok");
          else setBadge("tempStatus", "Fever / High", "bad");
        }

        if (v.heart_rate === SENSOR_NOT_CONNECTED) {
          setMetricValue("liveHrBox", "liveHr", "liveHrUnit", SENSOR_NOT_CONNECTED, "BPM");
          setBadge("hrStatus", "Disconnected", "bad");
        } else if (typeof v.heart_rate !== "number") {
          setMetricValue("liveHrBox", "liveHr", "liveHrUnit", "--", "BPM");
          setBadge("hrStatus", v.finger_present ? "Calculating BPM" : "Place Finger on Sensor", "warn");
        } else {
          const hrNum = Number(v.heart_rate);
          setMetricValue("liveHrBox", "liveHr", "liveHrUnit", hrNum, "BPM");
          if (hrNum >= 60 && hrNum <= 100) setBadge("hrStatus", "Normal", "ok");
          else setBadge("hrStatus", "Abnormal", "bad");
        }

        if (v.stress_pct === SENSOR_NOT_CONNECTED || typeof v.stress_pct !== "number") {
          latestStressVal = SENSOR_NOT_CONNECTED;
          setMetricValue("liveStressBox", "liveStress", "liveStressUnit", SENSOR_NOT_CONNECTED, "%");
          setBadge("gsrStatus", "Disconnected", "bad");
        } else {
          const pct = Math.min(100, Math.max(0, Math.round(Number(v.stress_pct))));
          latestStressVal = pct;
          setMetricValue("liveStressBox", "liveStress", "liveStressUnit", pct, "%");
          if (pct < 40) setBadge("gsrStatus", "Calm", "ok");
          else if (pct < 70) setBadge("gsrStatus", "Moderate", "warn");
          else setBadge("gsrStatus", "Elevated", "bad");
        }

        const motEl = document.getElementById("liveMotion");
        if (typeof v.patient_moving !== "boolean") {
          latestStability = SENSOR_NOT_CONNECTED;
          motEl.textContent = SENSOR_NOT_CONNECTED;
          motEl.classList.add("disconnected");
          setBadge("motionStatus", "Disconnected", "bad");
        } else if (v.patient_moving) {
          latestStability = "Moving";
          motEl.textContent = "Moving";
          motEl.classList.remove("disconnected");
          setBadge("motionStatus", "Please Hold Still", "bad");
        } else {
          latestStability = "Steady";
          motEl.textContent = "Steady";
          motEl.classList.remove("disconnected");
          setBadge("motionStatus", "Good Posture", "ok");
        }
      } catch (e) {
        document.getElementById("devicePill").classList.remove("online");
        document.getElementById("deviceText").textContent = "Server Offline";
        resetLiveCardsDisconnected();
      }
    }

    async function loadSavedRecords() {
      const res = await fetch("/api/records", { cache: "no-store" });
      if (!res.ok) { openDoctorPortal(); return; }
      allSavedRecords = await res.json();
      renderRecordsTable(allSavedRecords);
    }

    function filterRecords() {
      const q = document.getElementById("searchId").value.trim().toLowerCase();
      renderRecordsTable(allSavedRecords.filter(r => r.patient_id.toLowerCase().includes(q) || (r.patient_name || "").toLowerCase().includes(q)));
    }

    function fmtCell(val, suffix) {
      if (isDisconnected(val)) return `<span style="color:var(--bad); font-weight:700;">${SENSOR_NOT_CONNECTED}</span>`;
      return `${val}${suffix || ""}`;
    }

    function renderRecordsTable(rows) {
      const tbody = document.getElementById("savedTableBody");
      if (rows.length === 0) { tbody.innerHTML = `<tr><td colspan="7" style="color:var(--sub);">No records found.</td></tr>`; return; }
      tbody.innerHTML = rows.map(r => `
        <tr class="clickable" onclick="viewSingleReport('${r.patient_id}')">
          <td><strong>${r.patient_id}</strong></td>
          <td>${r.patient_name || "--"}</td>
          <td>${fmtCell(r.temp_c, " °C")}</td>
          <td>${fmtCell(r.heart_rate, " BPM")}</td>
          <td>${(r.bp_sys && r.bp_dia) ? r.bp_sys + "/" + r.bp_dia + " mmHg" : "--"}</td>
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
      document.getElementById("repTitle").textContent = `Patient Report: ${r.patient_name} (${r.patient_id}) · Recorded ${r.updated_at}`;
      document.getElementById("repGrid").innerHTML = `
        <div class="vital"><div class="v-label">Body Temperature</div><div class="v-big ${isDisconnected(r.temp_c) ? 'disconnected' : ''}">${isDisconnected(r.temp_c) ? SENSOR_NOT_CONNECTED : r.temp_c + '<span class="v-unit">°C</span>'}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.temp_c ?? "--"} °C</div></div>
        <div class="vital"><div class="v-label">Pulse Rate</div><div class="v-big ${isDisconnected(r.heart_rate) ? 'disconnected' : ''}">${isDisconnected(r.heart_rate) ? SENSOR_NOT_CONNECTED : r.heart_rate + '<span class="v-unit">BPM</span>'}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.heart_rate ?? "--"} BPM</div></div>
        <div class="vital"><div class="v-label">Blood Pressure</div><div class="v-big">${(r.bp_sys && r.bp_dia) ? r.bp_sys + "/" + r.bp_dia : "--/--"}<span class="v-unit">mmHg</span></div><div class="v-note">Omron HEM-8712 Entry</div></div>
        <div class="vital"><div class="v-label">Stress Level</div><div class="v-big ${isDisconnected(r.stress_pct) ? 'disconnected' : ''}">${isDisconnected(r.stress_pct) ? SENSOR_NOT_CONNECTED : r.stress_pct + '<span class="v-unit">%</span>'}</div><div class="v-note">Session Peak Max: ${latestMaxVitals.stress_pct ?? "--"}%</div></div>
        <div class="vital"><div class="v-label">Body Movement</div><div class="v-big ${isDisconnected(r.stability) ? 'disconnected' : ''}" style="${isDisconnected(r.stability) ? '' : 'font-size:2.1rem;'}">${r.stability || SENSOR_NOT_CONNECTED}</div><div class="v-note">MPU6050 Posture Check</div></div>
      `;
      box.scrollIntoView({ behavior: "smooth" });
    }

    (async () => {
      const res = await fetch("/api/me", { cache: "no-store" });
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
        return no_store_json({"error": "All fields are required."}, 400)
    if not is_valid_gmail(email):
        return no_store_json({"error": "Doctors only: please use a @gmail.com address."}, 400)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT email FROM doctors WHERE email = ?", (email,))
    if c.fetchone():
        conn.close()
        return no_store_json({"error": "Gmail already registered. Please log in."}, 400)
    c.execute("INSERT INTO doctors (email, doctor_name, password_hash, created_at) VALUES (?, ?, ?, ?)",
              (email, name, generate_password_hash(password), datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    conn.close()
    session["doctor"] = {"email": email, "doctor_name": name}
    return no_store_json({"status": "ok", "doctor": session["doctor"]}, 200)


@app.route("/api/login", methods=["POST"])
def doctor_login():
    data = request.get_json(force=True)
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    if not is_valid_gmail(email):
        return no_store_json({"error": "Only @gmail.com doctor accounts are allowed."}, 400)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT email, doctor_name, password_hash FROM doctors WHERE email = ?", (email,))
    row = c.fetchone()
    conn.close()
    if not row or not check_password_hash(row[2], password):
        return no_store_json({"error": "Invalid Gmail or password."}, 401)
    session["doctor"] = {"email": row[0], "doctor_name": row[1]}
    return no_store_json({"status": "ok", "doctor": session["doctor"]}, 200)


@app.route("/api/logout", methods=["POST"])
def doctor_logout():
    session.pop("doctor", None)
    return no_store_json({"status": "ok"}, 200)


@app.route("/api/me", methods=["GET"])
def who_am_i():
    if "doctor" in session:
        return no_store_json({"logged_in": True, "doctor": session["doctor"]}, 200)
    return no_store_json({"logged_in": False}, 200)


@app.route("/api/session", methods=["POST"])
def set_session():
    data = request.get_json(force=True)
    active_session["patient_id"] = data.get("patient_id", "P-1001")
    active_session["patient_name"] = data.get("patient_name", "Walk-In Patient")
    return no_store_json({"status": "ok"}, 200)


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

    temp_num = parse_number(payload.get("temp_c"))
    temp_v = round(temp_num, 1) if (temp_num is not None and 15.0 <= temp_num <= 45.0) else SENSOR_NOT_CONNECTED

    ir_num = parse_number(payload.get("ir_raw"))
    ir_v = int(ir_num) if (ir_num is not None and ir_num > 0) else SENSOR_NOT_CONNECTED
    finger_present = bool(payload.get("finger_present", False)) and (isinstance(ir_v, int) and ir_v > 50000)

    hr_raw = payload.get("heart_rate")
    if isinstance(hr_raw, str) and hr_raw.strip().lower() == "sensor not connected":
        hr_v = SENSOR_NOT_CONNECTED
    else:
        hr_num = parse_number(hr_raw)
        if hr_num is not None and 45 <= hr_num <= 180 and finger_present:
            hr_v = int(round(hr_num))
        else:
            hr_v = SENSOR_NOT_CONNECTED if ir_v == SENSOR_NOT_CONNECTED else "--"

    gsr_num = parse_number(payload.get("gsr_raw"))
    gsr_v = int(round(gsr_num)) if (gsr_num is not None and 5 <= gsr_num <= 4090) else SENSOR_NOT_CONNECTED

    stress_num = parse_number(payload.get("stress_pct"))
    if stress_num is not None and 0 <= stress_num <= 100:
        stress_v = int(round(stress_num))
    elif isinstance(gsr_v, int):
        stress_v = min(100, max(0, round((gsr_v / 4095.0) * 100)))
    else:
        stress_v = SENSOR_NOT_CONNECTED

    moving_v = parse_bool_or_disconnected(payload.get("patient_moving"))

    live_data = {
        "temp_c": temp_v,
        "heart_rate": hr_v,
        "ir_raw": ir_v,
        "finger_present": finger_present,
        "gsr_raw": gsr_v,
        "stress_pct": stress_v,
        "patient_moving": moving_v,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    active_session["live"] = dict(live_data)
    update_max_vitals(live_data)

    return no_store_json({"status": "ok", "live": live_data, "max": max_vitals}, 200)


@app.route("/api/live", methods=["GET"])
def get_live():
    connected = (time.time() - last_esp32_heartbeat) <= HEARTBEAT_TIMEOUT_SEC if last_esp32_heartbeat > 0 else False
    return no_store_json({
        "device_connected": connected,
        "session": active_session,
        "live": active_session["live"] if connected else {},
        "max": max_vitals,
    }, 200)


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
        pid, pname,
        v.get("temp_c", SENSOR_NOT_CONNECTED),
        v.get("heart_rate", SENSOR_NOT_CONNECTED),
        data.get("bp_sys"), data.get("bp_dia"),
        "Not in use",
        data.get("stress_pct", v.get("stress_pct", SENSOR_NOT_CONNECTED)),
        data.get("stability", SENSOR_NOT_CONNECTED),
        now_str,
    ))
    conn.commit()
    conn.close()
    return no_store_json({"status": "saved", "patient_id": pid}, 200)


@app.route("/api/records", methods=["GET"])
def list_records():
    if "doctor" not in session:
        return no_store_json({"error": "Doctor login required"}, 401)
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM records ORDER BY updated_at DESC")
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return no_store_json(rows, 200)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True, use_reloader=False)
