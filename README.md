# SupplyNet — Multi-Agent Autonomous Fleet Route & Disruption Intelligence
> ###  Zero Friction Logistics
<p align = "middle">
  <img width="1000"  alt="download (1)" src="https://github.com/user-attachments/assets/cf614bd6-16c3-453c-b23d-c81b261d771f" />

</p>


<table align="center">
  <tr>
    <td align="center" width="50%">
      <a href="https://youtu.be/7Y4hcewd6bo">
    <img width="1875" height="957" alt="compressed_2026-12-17_11-53" src="https://github.com/user-attachments/assets/d7692715-070d-4c54-9f25-ac06e53ecc86" />
      </a>
      <br />
      <sub><b>Hands-on Demo Video</b></sub>
    </td>
    <td align="center" width="50%">
      <a href="https://www.linkedin.com/feed/update/urn:li:ugcPost:7475110578689060865/">
       <img width="1878" height="969" alt="compressed_2026-12-17_11-50" src="https://github.com/user-attachments/assets/1a25f91e-5037-4ebc-9a36-8d12192a1e52" />
      </a>
      <br />
      <sub><b>Live Preview</b></sub>
    </td>
  </tr>
</table>





SupplyNet is an enterprise logistics and autonomous fleet management platform featuring multi-objective route optimization, live GPS telematics simulation, disruption detection, and dynamic rerouting.

---
## Create Your Own Organisation
<img width="1000"  alt="Untitled design (8) (1)" src="https://github.com/user-attachments/assets/82ba2932-524b-4d87-b29b-3bbf18037237" />

## 📖 Architecture & Telematics Guide
For in-depth documentation on how the FastAPI simulation engine works, how the Flask routes synchronize with MySQL, and how the Google Maps tracking UI operates, please see:
- 📄 **[GPS_SIMULATION_ENGINE.md](GPS_SIMULATION_ENGINE.md)** — In-depth physics, geodesic formulas, FastAPI simulator internals, and endpoint documentation.
- 📄 **[SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md)** — Complete full-stack system architecture, data models, and sequence workflows.

---

## 🚀 Running the Project Locally

### 1. Start the FastAPI Simulation Server
```bash
uvicorn main3:app --host 0.0.0.0 --port 8000 --reload
```

### 2. Start the Flask Web Application
```bash
python run.py
```
Visit `http://localhost:5000` in your browser.



Set-Location "C:\Users\priya\Downloads\SupplyNet-Web" 
