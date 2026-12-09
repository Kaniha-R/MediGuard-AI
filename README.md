# MediGuard AI — Intelligent Medicine Supply & Shortage Prediction Platform

> **Prototype Disclaimer:** MediGuard AI is a hackathon decision-support prototype built strictly with **simulated data**. It is **not** intended for real clinical, pharmacy, or hospital deployment, and the demo role switcher is **not** production authentication.

## Overview

MediGuard AI helps healthcare supply-chain teams prevent essential medicine stockouts before they occur by combining:

1. **Multi-Facility Inventory & Batch Governance** — Track facilities, medicines, batch expiry dates, supplier lead times, safety stocks, and inter-facility transport distances.
2. **Predictive Stockout Intelligence** — Compute average daily consumption, forecast demand using **Scikit-learn Ridge Regression** (trend + weekly seasonality when >=14 days of history exist, with honest residual/holdout MAE and transparent fallback to moving average), estimate days remaining (safely handling zero consumption), and classify risk (`Critical`, `High`, `Medium`, `Low`).
3. **Medicine Expiry & FEFO Intelligence** — Categorize batches across Expired, 1–7, 8–15, 16–30, and 31–60 day horizons; simulate FEFO dispensing to estimate likely unused quantities; and enforce strict exclusion of expired stock.
4. **Smart Redistribution Engine** — Dynamically match predicted shortages to facilities with transferable surplus while preserving source safety stock, prioritizing near-expiry FEFO batches, enforcing transport feasibility, and capping quantities to what remains usable at the destination. Proposals require explicit human confirmation (`pending` -> `approved` -> `completed` / `rejected`) with full audit history.
5. **Procurement Planning** — Compute `Reorder Point = Lead-Time Demand + Safety Stock` and `Recommended Qty = max(0, ceil(Reorder Point - (Usable + Confirmed Incoming)))`, preventing duplicate recommendations for open shortages.
6. **AI Decision Intelligence Center** — Separates **Verified Computed Facts** from **AI Decision Explanations**. Runs 100% offline using a deterministic local rule-based engine by default, with optional `GEMINI_API_KEY` enhancement.
7. **Reports & CSV Exports** — Export inventory, stockout predictions, expiry risk, redistribution proposals, procurement plans, and audit logs.

---

## Tech Stack

- **Backend:** Python 3, Flask 3, SQLAlchemy, SQLite
- **Analytics & ML:** Pandas, NumPy, Scikit-learn
- **Frontend:** Jinja2 HTML5 templates, CSS3, Vanilla JavaScript, Bootstrap 5.3 (vendored locally), Chart.js 4.4 (vendored locally)
- **Offline Ready:** Works locally with zero internet connection after dependencies are installed.

---

## Seeded Demo Scenario (Facilities A, B, C & Medicines X, Y, Z)

Upon first launch (or clicking **Reset Demo Scenario**), the database is seeded with 5 facilities (`FAC-A` through `FAC-E`) and 11 medicines (including `MED-X`, `MED-Y`, `MED-Z`):

- **Facility A (`FAC-A`) — Medicine X (`MED-X`, Amoxicillin 500mg):** `5 packs` usable stock, ~`1.25 packs/day` simulated consumption -> **~4.0 days remaining** (`Critical` risk, safety stock `10`, lead time `7d`).
- **Facility B (`FAC-B`) — Medicine X (`MED-X`):** `100 packs` usable stock (`25 packs` expiring in 13 days + `75 packs` expiring in 180 days), safety stock `30` -> `70 packs` transferable surplus.
- **Facility C (`FAC-C`) — Medicine X (`MED-X`):** `20 packs` usable stock, ~`1.0 packs/day` consumption.
- **Dynamic Engine Output:** Instead of hardcoding an answer, the redistribution engine dynamically computes the shortage at `FAC-A`, checks the `42 km` (1-day transit) route from `FAC-B`, selects the near-expiry batch via FEFO, verifies shelf life after transit at `FAC-A`'s consumption rate, and proposes a feasible transfer quantity while leaving `FAC-B`'s safety stock intact.

---

## Quick Start & Run Guide

### 1. Create a Virtual Environment & Install Dependencies
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure Environment (Optional)
```bash
cp .env.example .env
```
No API keys are required. Everything runs locally and offline by default.

### 3. Run Automated Tests
```bash
python -m unittest discover -s tests -v
```

### 4. Start the Web Application
```bash
python run.py
```
Open your browser at `http://127.0.0.1:5000` and select a demo role to enter the dashboard.

---

## Project Structure

```text
MediGuard AI/
├── app/
│   ├── __init__.py          # Flask app factory, CSRF protection, error handlers
│   ├── config.py            # Environment & testing configurations
│   ├── extensions.py        # SQLAlchemy instance
│   ├── models.py            # Facility, Medicine, StockBatch, Policy, Proposal, Procurement, AuditLog
│   ├── security.py          # CSRF tokens, demo role helpers, input validation
│   ├── routes/              # main, inventory, intelligence, api blueprints
│   ├── services/            # analytics, prediction, expiry, redistribution, procurement, ai_explainer, reports, seed
│   ├── static/              # Custom CSS, JS, and vendored Bootstrap 5 & Chart.js
│   └── templates/           # Jinja2 templates for all pages & error views
├── tests/                   # Unit and integration tests
├── run.py                   # Application entry point
├── requirements.txt
├── .env.example
└── .gitignore
```
