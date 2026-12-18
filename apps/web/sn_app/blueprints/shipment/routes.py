from flask import request, render_template, redirect, url_for, Blueprint, flash, jsonify
from flask_login import login_user, logout_user, current_user, login_required
import os
import requests
from sn_app.app import db, bcrypt
from sn_app.blueprints.auth.models import User, Note

from sn_app.blueprints.shipment.models import (
    Truck,
    Shipment,
    CargoDocument,
    Route,
    TripCityCheckpoint,
    GPSUpdate,
    Disruption,
    RerouteLog
)

# ----------------------------------------------------------------------
# BLUEPRINT CONFIGURATION
# ----------------------------------------------------------------------
shipment = Blueprint(
    'shipment',
    __name__,
    template_folder='templates'
)

# Base URL for the FastAPI simulation and optimization engine.
# Can be switched between local (http://localhost:8000) and Vercel cloud by setting FASTAPI_AGENT_URL in .env.
FASTAPI_AGENT_URL = os.getenv("FASTAPI_AGENT_URL", "http://localhost:8000").rstrip("/")


# ----------------------------------------------------------------------
# 1. CREATE SHIPMENT & INITIAL ROUTE OPTIMIZATION
# ----------------------------------------------------------------------
@shipment.route('/create', methods=['GET', 'POST'])
@login_required
def create_shipment():
    """
    Handles creating a new shipment and requesting multi-objective route optimization.

    Workflow:
      1. POST:
         a. Validates that the selected truck exists, is active, and belongs to the current user.
         b. Extracts cargo specs (weight, type, value) and endpoints (lat/lon, PIN codes).
         c. Inserts base 'Shipment' and 'CargoDocument' rows into MySQL within a database transaction.
         d. Calls FastAPI '/api/v1/optimize-route' passing truck axle limits, cargo weight, and coordinates.
         e. Parses the returned GeoJSON LineString geometry and saves the 'PRIMARY' Route.
         f. Parses returned corridor checkpoints and inserts sequential 'TripCityCheckpoint' rows.
         g. Commits the transaction and redirects or returns JSON.
      2. GET:
         Renders the shipment creation view along with the user's active trucks and existing shipments.
    """
    if request.method == 'POST':
        data = request.get_json() if request.is_json else request.form

        # --- STEP 1: Verify Truck Authorization ---
        truck_id = data.get('truck_id')
        truck = db.session.get(Truck, truck_id) if truck_id else None

        # Ensure the selected truck is valid and owned by the logged-in enterprise account
        if not truck or truck.user_id != current_user.id:
            if request.is_json:
                return jsonify({"error": "Unauthorized or invalid truck selected"}), 400
            flash("Unauthorized or invalid truck selected.", "danger")
            return redirect(url_for('shipment.create_shipment'))

        # Utility to parse incoming string numbers to float safely
        def parse_float(val, default=None):
            try:
                return float(val) if val is not None and str(val).strip() != '' else default
            except (ValueError, TypeError):
                return default

        try:
            # --- STEP 2: Create Base Shipment Entity ---
            new_shipment = Shipment(
                user_id=current_user.id,
                truck_id=truck.id,
                cargo_type=data.get('cargo_type', '').strip(),
                total_weight_kg=parse_float(data.get('total_weight_kg'), 0.0),
                origin_lat=parse_float(data.get('origin_lat')),
                origin_lon=parse_float(data.get('origin_lon')),
                destination_lat=parse_float(data.get('destination_lat')),
                destination_lon=parse_float(data.get('destination_lon')),
                origin_pin=data.get('origin_pin', '').strip() or None,
                destination_pin=data.get('destination_pin', '').strip() or None,
                priority=data.get('priority', 'MEDIUM'),
                consignment_value=parse_float(data.get('consignment_value')),
                status='CREATED'
            )
            db.session.add(new_shipment)
            db.session.flush()  # Generates string UUID primary key for new_shipment.id

            # --- STEP 3: Create Cargo Compliance Documentation Record ---
            cargo_doc = CargoDocument(
                shipment_id=new_shipment.id,
                supplier_gstin=data.get('supplier_gstin', '').strip() or None,
                recipient_gstin=data.get('recipient_gstin', '').strip() or None,
                invoice_number=data.get('invoice_number', '').strip() or None,
                hsn_code=data.get('hsn_code', '').strip() or None,
                consignment_value=parse_float(data.get('consignment_value')),
                transporter_doc_no=data.get('transporter_doc_no', '').strip() or None
            )
            db.session.add(cargo_doc)
            db.session.commit()

        except Exception as e:
            db.session.rollback()
            if request.is_json:
                return jsonify({"error": f"Failed to save shipment: {str(e)}"}), 500
            flash(f"Error saving shipment: {str(e)}", "danger")
            return redirect(url_for('shipment.create_shipment'))

        # --- STEP 4: Call FastAPI Optimization Engine ---
        # Payload conforms to OptimizationRequest schema expected by /api/v1/optimize-route
        opt_payload = {
            "shipment_id": new_shipment.id,
            "priority": new_shipment.priority,
            "constraints": {
                "gvw_kg": parse_float(truck.gvw_kg, 0.0),
                "axle_count": truck.axle_count or 2,
                "height_m": parse_float(truck.height_m, 0.0),
                "width_m": parse_float(truck.width_m, 0.0)
            },
            "origin": {
                "lat": float(new_shipment.origin_lat),
                "lon": float(new_shipment.origin_lon),
                "pin": new_shipment.origin_pin
            },
            "destination": {
                "lat": float(new_shipment.destination_lat),
                "lon": float(new_shipment.destination_lon),
                "pin": new_shipment.destination_pin
            },
            "cargo": {
                "type": new_shipment.cargo_type,
                "weight_kg": float(new_shipment.total_weight_kg or 0),
                "value": float(new_shipment.consignment_value or 0)
            }
        }

        try:
            # Query optimization engine with a 15-second timeout
            resp = requests.post(f"{FASTAPI_AGENT_URL}/api/v1/optimize-route", json=opt_payload, timeout=15)

            if resp.status_code == 200:
                opt_data = resp.json()
                sel_route = opt_data.get('selected_route', {})

                # --- STEP 5: Save Primary Optimized Highway Route ---
                active_route = Route(
                    shipment_id=new_shipment.id,
                    route_type='PRIMARY',
                    is_active=True,
                    origin_lat=new_shipment.origin_lat,
                    origin_lon=new_shipment.origin_lon,
                    destination_lat=new_shipment.destination_lat,
                    destination_lon=new_shipment.destination_lon,
                    distance_km=parse_float(sel_route.get('distance_km')),
                    duration_minutes=parse_float(sel_route.get('duration_minutes')),
                    fuel_cost=parse_float(sel_route.get('fuel_cost')),
                    toll_cost=parse_float(sel_route.get('toll_cost')),
                    road_risk_score=parse_float(sel_route.get('road_risk_score')),
                    weather_risk_score=parse_float(sel_route.get('weather_risk_score')),
                    optimization_score=parse_float(sel_route.get('objective_j_score')),
                    geometry=sel_route.get('geometry')  # Standard GeoJSON LineString dict stored in MySQL JSON column
                )
                db.session.add(active_route)

                # --- STEP 6: Save Planned Highway Checkpoints ---
                for cp in opt_data.get('checkpoints', []):
                    checkpoint = TripCityCheckpoint(
                        shipment_id=new_shipment.id,
                        sequence_order=cp['order'],
                        city_name=cp['city_name'],
                        latitude=parse_float(cp['lat']),
                        longitude=parse_float(cp['lon']),
                        status='PENDING'
                    )
                    db.session.add(checkpoint)

                db.session.commit()
                flash("Shipment created and route successfully optimized!", "success")
            else:
                flash(f"Shipment created, but optimization service returned status {resp.status_code}.", "warning")

        except Exception as e:
            db.session.rollback()
            print(f"Error calling optimization agent: {str(e)}")
            flash("Shipment created, but optimization agent was unreachable.", "warning")

        # Handle JSON client responses vs standard browser form POST
        if request.is_json:
            return jsonify({
                "message": "Shipment created & optimized",
                "shipment_id": new_shipment.id
            }), 201

        trucks = Truck.query.filter_by(user_id=current_user.id, active=True).all()
        user_shipments = Shipment.query.filter_by(user_id=current_user.id).order_by(Shipment.created_at.desc()).all()
        return render_template('shipment/shipments.html', trucks=trucks, shipments=user_shipments)

    # GET Request: Render shipment list directory & truck options for modal creation form
    trucks = Truck.query.filter_by(user_id=current_user.id, active=True).all()
    user_shipments = Shipment.query.filter_by(user_id=current_user.id).order_by(Shipment.created_at.desc()).all()
    return render_template('shipment/shipments.html', trucks=trucks, shipments=user_shipments)


# ----------------------------------------------------------------------
# 2. SHIPMENT DIRECTORY & STATUS MANAGEMENT
# ----------------------------------------------------------------------
@shipment.route('/manage', methods=['GET'])
@login_required
def manage_shipments():
    """
    Renders the fleet operations dashboard with all shipments, assigned trucks,
    and associated route metrics for the authenticated user.
    """
    trucks = Truck.query.filter_by(user_id=current_user.id, active=True).all()
    user_shipments = Shipment.query.filter_by(user_id=current_user.id).order_by(Shipment.created_at.desc()).all()
    return render_template('shipment/manage_shipments.html', shipments=user_shipments, trucks=trucks)


@shipment.route('/shipments/<shipment_id>/status', methods=['POST'])
@login_required
def update_shipment_status(shipment_id):
    """
    Allows dispatchers to manually transition a shipment's operational status.
    Allowed statuses: CREATED, EN_ROUTE, REROUTED, DELIVERED, CANCELLED.
    """
    shipment_obj = Shipment.query.filter_by(id=shipment_id, user_id=current_user.id).first_or_404()
    new_status = request.form.get('status')

    if new_status in ['CREATED', 'EN_ROUTE', 'REROUTED', 'DELIVERED', 'CANCELLED']:
        shipment_obj.status = new_status
        db.session.commit()
        flash(f"Shipment status updated to {new_status}.", "info")
    else:
        flash("Invalid status selection.", "danger")

    trucks = Truck.query.filter_by(user_id=current_user.id, active=True).all()
    user_shipments = Shipment.query.filter_by(user_id=current_user.id).order_by(Shipment.created_at.desc()).all()
    return render_template('shipment/shipments.html', trucks=trucks, shipments=user_shipments)


# ----------------------------------------------------------------------
# 3. SHIPMENT DETAIL & LIVE TELEMATICS TRACKING PAGE
# ----------------------------------------------------------------------
@shipment.route('/<shipment_id>', methods=['GET'])
def get_shipment_detail(shipment_id):
    """
    Loads and renders the live telematics tracking page (shipment_detail.html).
    Passes the shipment entity, active optimized route geometry, ordered corridor checkpoints,
    and the target FastAPI simulation endpoint URL for browser polling.
    """
    shipment = Shipment.query.get_or_404(shipment_id)
    # Fetch primary active route containing GeoJSON polyline geometry
    active_route = Route.query.filter_by(shipment_id=shipment.id, is_active=True).first()
    # Fetch ordered corridor checkpoints (Chandigarh -> Delhi -> Agra -> Visakhapatnam)
    checkpoints = TripCityCheckpoint.query.filter_by(shipment_id=shipment.id).order_by(TripCityCheckpoint.sequence_order.asc()).all()
    # Fetch recent historical GPS breadcrumbs
    latest_gps = GPSUpdate.query.filter_by(shipment_id=shipment.id).order_by(GPSUpdate.timestamp.desc()).limit(15).all()
    google_maps_api_key = os.getenv("GOOGLE_MAPS_API_KEY", "")

    return render_template(
        'shipment/shipment_detail.html',
        shipment=shipment,
        active_route=active_route,
        checkpoints=checkpoints,
        latest_gps=latest_gps,
        fastapi_url=FASTAPI_AGENT_URL,
        google_maps_api_key=google_maps_api_key
    )


# ----------------------------------------------------------------------
# 4. START TRANSIT & TRIGGER FASTAPI GPS SIMULATOR
# ----------------------------------------------------------------------
@shipment.route('/<shipment_id>/start-transit', methods=['POST'])
@login_required
def start_transit(shipment_id):
    """
    Triggers the start of live vehicle transit and initializes the GPS simulator.

    Process:
      1. Verifies the shipment exists, is authorized, and has an active route with geometry.
      2. Assembles a payload including truck_id, route_id, speed (60 km/h), ticker interval (30s),
         and inline route geometry.
      3. Sends a POST request to FastAPI '/api/v1/simulations'.
      4. On success (200/201): Updates Shipment.status to 'EN_ROUTE' in MySQL.
      5. On conflict (409): Gracefully reconnects to the existing active simulation without failing.
      6. Returns the simulation_id to the frontend so the client can begin polling.
    """
    shipment_obj = Shipment.query.filter_by(id=shipment_id, user_id=current_user.id).first_or_404()
    active_route = Route.query.filter_by(shipment_id=shipment_obj.id, is_active=True).first()

    if not active_route or not active_route.geometry:
        return jsonify({"error": "No optimized active route found to simulate."}), 400

    if not shipment_obj.truck_id:
        return jsonify({"error": "No truck/vehicle assigned to this shipment."}), 400

    # Payload formatted to match FastAPI and MySQL database models
    sim_payload = {
        "vehicle_id": str(shipment_obj.truck_id),
        "truck_id": str(shipment_obj.truck_id),
        "shipment_id": str(shipment_obj.id),
        "route_id": str(active_route.id),
        "speed_kmh": 60.0,
        "speed_kmph": 60.0,
        "interval_seconds": 30,
        "auto_start": True,
        "geometry": active_route.geometry,
        "distance_km": float(active_route.distance_km) if active_route.distance_km else None,
        "duration_seconds": float(active_route.duration_minutes * 60) if active_route.duration_minutes else None,
        "origin": {
            "lat": float(active_route.origin_lat),
            "lon": float(active_route.origin_lon)
        },
        "destination": {
            "lat": float(active_route.destination_lat),
            "lon": float(active_route.destination_lon)
        }
    }

    try:
        resp = requests.post(f"{FASTAPI_AGENT_URL}/api/v1/simulations", json=sim_payload, timeout=10)

        if resp.status_code in [200, 201]:
            sim_data = resp.json()

            # Mark shipment status as EN_ROUTE in MySQL
            shipment_obj.status = 'EN_ROUTE'
            db.session.commit()

            sim_id = sim_data.get("simulation_id") or sim_data.get("id") or sim_data.get("vehicle_id") or str(shipment_obj.truck_id)

            return jsonify({
                "message": "Transit started. GPS simulation running in memory.",
                "shipment_id": str(shipment_obj.id),
                "simulation_id": sim_id,
                "data": sim_data
            }), 200

        elif resp.status_code == 409:
            # Simulation already running in memory - reconnect to active telemetry stream
            try:
                exist_resp = requests.get(f"{FASTAPI_AGENT_URL}/api/v1/simulations/{shipment_obj.truck_id}", timeout=5)
                if exist_resp.status_code == 200:
                    sim_data = exist_resp.json()
                    shipment_obj.status = 'EN_ROUTE'
                    db.session.commit()
                    sim_id = sim_data.get("simulation_id") or sim_data.get("id") or str(shipment_obj.truck_id)
                    return jsonify({
                        "message": "Reconnected to existing transit simulation.",
                        "shipment_id": str(shipment_obj.id),
                        "simulation_id": sim_id,
                        "data": sim_data
                    }), 200
            except Exception:
                pass
            return jsonify({"error": "Simulation already running for this truck."}), 409

        elif resp.status_code == 422:
            return jsonify({
                "error": "FastAPI Validation Error",
                "details": resp.json().get("detail")
            }), 422

        else:
            return jsonify({
                "error": f"FastAPI error ({resp.status_code}): {resp.text}"
            }), resp.status_code

    except Exception as e:
        return jsonify({"error": f"Connection error to FastAPI agent: {str(e)}"}), 500


# ----------------------------------------------------------------------
# 5. TELEMETRY TICK PROXY (Auto-Recovery & MySQL Synchronization)
# ----------------------------------------------------------------------
@shipment.route('/<shipment_id>/telemetry-tick', methods=['POST'])
def telemetry_tick(shipment_id):
    """
    Orchestration endpoint called by the frontend tracking loop every 2 seconds.

    Responsibilities:
      1. Ticks the vehicle position forward on the FastAPI simulation engine.
      2. Auto-heals: If FastAPI reloaded or restarted, auto-recreates the simulation from MySQL route data.
      3. Records the updated position into MySQL 'gps_updates' table.
      4. Auto-completion: When route progress reaches 100% or status is COMPLETED, marks shipment DELIVERED.
      5. Returns real-time coordinates, speed, heading, and progress back to the browser.
    """
    shipment_obj = db.session.get(Shipment, shipment_id)
    if not shipment_obj:
        return jsonify({"error": "Shipment not found"}), 404

    active_route = Route.query.filter_by(shipment_id=shipment_obj.id, is_active=True).first()
    data = request.get_json(silent=True) or {}
    advance_seconds = float(data.get('advance_seconds', 30.0))
    truck_id = str(shipment_obj.truck_id or shipment_obj.id)

    sim_data = None

    # Step A: Request the next tick from FastAPI simulator
    try:
        tick_resp = requests.post(
            f"{FASTAPI_AGENT_URL}/api/v1/simulations/{truck_id}/tick",
            json={"advance_seconds": advance_seconds},
            timeout=4
        )
        if tick_resp.status_code == 200:
            sim_data = tick_resp.json()
        elif tick_resp.status_code == 404:
            # Auto-Recovery: Simulation was lost in memory (e.g. FastAPI server reload).
            # Auto-register and start simulation on-the-fly using the database route geometry.
            sim_payload = {
                "vehicle_id": truck_id,
                "truck_id": truck_id,
                "shipment_id": str(shipment_obj.id),
                "route_id": str(active_route.id) if active_route else str(shipment_obj.id),
                "speed_kmh": 60.0,
                "interval_seconds": 30,
                "auto_start": True,
                "geometry": active_route.geometry if active_route else None,
                "origin": {"lat": float(shipment_obj.origin_lat), "lon": float(shipment_obj.origin_lon)},
                "destination": {"lat": float(shipment_obj.destination_lat), "lon": float(shipment_obj.destination_lon)}
            }
            start_resp = requests.post(f"{FASTAPI_AGENT_URL}/api/v1/simulations", json=sim_payload, timeout=5)
            if start_resp.status_code in [200, 201]:
                tick_resp = requests.post(
                    f"{FASTAPI_AGENT_URL}/api/v1/simulations/{truck_id}/tick",
                    json={"advance_seconds": advance_seconds},
                    timeout=4
                )
                if tick_resp.status_code == 200:
                    sim_data = tick_resp.json()
                else:
                    sim_data = start_resp.json()
    except Exception as e:
        print("FastAPI simulation tick error:", str(e))

    # Step B: Record the returned position into MySQL database
    if sim_data:
        lat = sim_data.get('latitude') or (sim_data.get('current_position', {}).get('lat') if sim_data.get('current_position') else sim_data.get('lat'))
        lon = sim_data.get('longitude') or (sim_data.get('current_position', {}).get('lon') if sim_data.get('current_position') else sim_data.get('lon'))
        if lat is not None and lon is not None:
            try:
                gps_entry = GPSUpdate(
                    shipment_id=shipment_obj.id,
                    truck_id=shipment_obj.truck_id,
                    latitude=float(lat),
                    longitude=float(lon),
                    speed_kmph=float(sim_data.get('speed_kmph') or sim_data.get('speed_kmh') or 60.0),
                    heading=float(sim_data.get('heading') or 0.0),
                    source='FASTAPI_SIMULATOR'
                )
                db.session.add(gps_entry)

                # Check if trip has reached destination
                progress = sim_data.get('route_progress_percent')
                if (progress is not None and float(progress) >= 100) or sim_data.get('status') == 'COMPLETED':
                    shipment_obj.status = 'DELIVERED'
                elif shipment_obj.status == 'CREATED':
                    shipment_obj.status = 'EN_ROUTE'

                db.session.commit()
            except Exception as dbe:
                db.session.rollback()
                print("Error saving GPSUpdate to MySQL:", str(dbe))

        return jsonify(sim_data), 200

    return jsonify({"error": "Could not advance simulation telemetry"}), 500


# ----------------------------------------------------------------------
# 6. RAW GPS UPDATE WEBHOOK RECEIVER
# ----------------------------------------------------------------------
@shipment.route('/<shipment_id>/record-gps', methods=['POST'])
@login_required
def record_gps_update(shipment_id):
    """
    Standard telematics receiver endpoint for raw GPS updates.
    Accepts latitude, longitude, speed, heading, and progress.
    Saves the update directly to the 'gps_updates' table.
    """
    shipment_obj = Shipment.query.filter_by(id=shipment_id, user_id=current_user.id).first_or_404()
    data = request.get_json()

    if not data or ('latitude' not in data and 'lat' not in data) or ('longitude' not in data and 'lon' not in data):
        return jsonify({"error": "Invalid GPS payload"}), 400

    lat = float(data.get('latitude') if data.get('latitude') is not None else data.get('lat'))
    lon = float(data.get('longitude') if data.get('longitude') is not None else data.get('lon'))
    speed = float(data.get('speed_kmph') if data.get('speed_kmph') is not None else data.get('speed_kmh', 60.0))
    heading = float(data.get('heading', 0.0))

    # Save incoming coordinate into MySQL gps_updates table
    gps_entry = GPSUpdate(
        shipment_id=shipment_obj.id,
        truck_id=shipment_obj.truck_id,
        latitude=lat,
        longitude=lon,
        speed_kmph=speed,
        heading=heading,
        source='FASTAPI_SIMULATOR'
    )

    db.session.add(gps_entry)

    # Automatically mark shipment as delivered once progress hits 100%
    progress = data.get('route_progress_percent')
    if (progress is not None and float(progress) >= 100) or data.get('status') == 'COMPLETED':
        shipment_obj.status = 'DELIVERED'

    db.session.commit()

    return jsonify({"message": "GPS update recorded", "gps_id": gps_entry.id}), 201


# ----------------------------------------------------------------------
# 7. DYNAMIC REROUTE CALLBACK (Agentic Disruption Engine)
# ----------------------------------------------------------------------
@shipment.route('/<shipment_id>/reroute', methods=['POST'])
def trigger_reroute(shipment_id):
    """
    Callback triggered when an autonomous AI agent detects a roadblock, weather storm,
    or protest along the highway corridor and calculates a bypass detour.

    Actions:
      1. Flags the blocked checkpoint as 'BYPASSED'.
      2. Inserts a new detour checkpoint node (e.g. bypassing Jhansi via detour city).
      3. Deactivates the existing 'PRIMARY' route and creates an active 'DETOUR' route.
      4. Appends reasoning to 'reroute_logs' audit trail.
    """
    data = request.get_json()
    shipment_obj = db.session.get(Shipment, shipment_id)
    if not shipment_obj:
        return jsonify({"error": "Shipment not found"}), 404

    blocked_city = data.get('blocked_city')
    bypass_city = data.get('bypass_city')

    # Update Checkpoints: Set old city to BYPASSED and insert new detour checkpoint
    blocked_cp = TripCityCheckpoint.query.filter_by(shipment_id=shipment_obj.id, city_name=blocked_city).first()
    if blocked_cp:
        blocked_cp.status = 'BYPASSED'
        blocked_seq = blocked_cp.sequence_order

        # Shift subsequent checkpoint sequence orders forward by 1
        TripCityCheckpoint.query.filter(
            TripCityCheckpoint.shipment_id == shipment_obj.id,
            TripCityCheckpoint.sequence_order > blocked_seq
        ).update({"sequence_order": TripCityCheckpoint.sequence_order + 1})

        new_cp = TripCityCheckpoint(
            shipment_id=shipment_obj.id,
            sequence_order=blocked_seq + 1,
            city_name=bypass_city,
            latitude=data.get('bypass_lat'),
            longitude=data.get('bypass_lon'),
            status='PENDING'
        )
        db.session.add(new_cp)

    # Deactivate current active route & insert new detour route
    Route.query.filter_by(shipment_id=shipment_obj.id, is_active=True).update({"is_active": False})

    new_route = Route(
        shipment_id=shipment_obj.id,
        route_type='DETOUR',
        is_active=True,
        origin_lat=shipment_obj.origin_lat,
        origin_lon=shipment_obj.origin_lon,
        destination_lat=shipment_obj.destination_lat,
        destination_lon=shipment_obj.destination_lon,
        distance_km=data.get('distance_km'),
        duration_minutes=data.get('duration_minutes'),
        fuel_cost=data.get('fuel_cost'),
        toll_cost=data.get('toll_cost'),
        geometry=data.get('new_geometry'),
        routing_provider='OSRM'
    )
    db.session.add(new_route)

    # Save LLM decision audit trail
    shipment_obj.status = 'REROUTED'
    reroute_log = RerouteLog(
        shipment_id=shipment_obj.id,
        disruption_id=data.get('disruption_id'),
        affected_city=blocked_city,
        bypass_city=bypass_city,
        llm_reasoning=data.get('reasoning', 'Rerouted due to disruption.')
    )
    db.session.add(reroute_log)
    db.session.commit()

    return jsonify({"message": "Shipment rerouted", "status": shipment_obj.status}), 200


# ----------------------------------------------------------------------
# 8. TRUCK FLEET MANAGEMENT & TOGGLES
# ----------------------------------------------------------------------
@shipment.route('/trucks', methods=['GET', 'POST'])
@login_required
def manage_trucks():
    """
    Fleet management interface to register new trucks and view existing fleet.
    Captures truck registration, vehicle type, capacity (tons), GVW (kg), and axle count.
    """
    if request.method == 'POST':
        registration_number = request.form.get('registration_number', '').strip().upper()
        truck_type = request.form.get('truck_type')
        capacity_tons = request.form.get('capacity_tons')
        gvw_kg = request.form.get('gvw_kg')
        axle_count = request.form.get('axle_count')
        height_m = request.form.get('height_m')
        width_m = request.form.get('width_m')

        # Basic form validation
        if not registration_number or not truck_type or not capacity_tons:
            flash("Registration number, truck type, and capacity are required.", "danger")
            return redirect(url_for('shipment.manage_trucks'))

        # Check for unique registration number
        existing_truck = Truck.query.filter_by(registration_number=registration_number).first()
        if existing_truck:
            flash(f"Truck with registration {registration_number} already exists.", "danger")
            return redirect(url_for('shipment.manage_trucks'))

        try:
            new_truck = Truck(
                user_id=current_user.id,
                registration_number=registration_number,
                truck_type=truck_type,
                capacity_tons=float(capacity_tons) if capacity_tons else None,
                gvw_kg=float(gvw_kg) if gvw_kg else None,
                axle_count=int(axle_count) if axle_count else 2,
                height_m=float(height_m) if height_m else None,
                width_m=float(width_m) if width_m else None,
                active=True
            )
            db.session.add(new_truck)
            db.session.commit()
            flash("Truck added successfully!", "success")
        except Exception as e:
            db.session.rollback()
            flash(f"Error saving truck: {str(e)}", "danger")

        return redirect(url_for('shipment.manage_trucks'))

    # GET Request: Load all trucks owned by the logged-in user
    user_trucks = Truck.query.filter_by(user_id=current_user.id).order_by(Truck.created_at.desc()).all()
    return render_template('shipment/trucks.html', trucks=user_trucks)


@shipment.route('/trucks/<truck_id>/toggle', methods=['POST'])
@login_required
def toggle_truck_status(truck_id):
    """
    Toggles a truck's operational availability between Active (eligible for dispatch)
    and Inactive (maintenance / out of service).
    """
    truck = Truck.query.filter_by(id=truck_id, user_id=current_user.id).first_or_404()
    truck.active = not truck.active
    db.session.commit()
    flash(f"Truck status updated to {'Active' if truck.active else 'Inactive'}.", "info")
    return redirect(url_for('shipment.manage_trucks'))