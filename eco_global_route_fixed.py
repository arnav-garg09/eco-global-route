import os
from dotenv import load_dotenv
from flask import Flask, request, jsonify, render_template_string
import requests
from google import genai

load_dotenv(override=True)

app = Flask(__name__)

ORS_API_KEY = os.environ.get("ORS_API_KEY", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

EMISSION_FACTORS = {
    "driving-car": 170,
    "cycling-regular": 0,
    "foot-walking": 0
}

MODE_NAMES = {
    "driving-car": "Car",
    "cycling-regular": "Bicycle",
    "foot-walking": "Walking"
}


@app.route("/")
def home():
    return render_template_string(HTML_PAGE)


# ============================================================
# SEARCH PLACES (PHOTON BY KOMOOT - NO KEY, AUTOCOMPLETE-FRIENDLY)
# ============================================================

@app.route("/api/search", methods=["GET"])
def search_place():
    text = request.args.get("text", "").strip()

    if not text:
        return jsonify({"error": "Please enter a place."}), 400

    url = "https://photon.komoot.io/api/"
    params = {
        "q": text,
        "limit": 6,
        "lang": "en"
    }
    headers = {
        "User-Agent": "EcoGlobalRoute/1.0 (student project)"
    }

    try:
        response = requests.get(url, params=params, headers=headers, timeout=15)

        if response.status_code != 200:
            print("SEARCH ERROR:", response.status_code, response.text[:300])
            return jsonify({
                "error": f"Place search failed ({response.status_code}). Try again shortly."
            }), 502

        data = response.json()
        results = []
        seen_labels = set()

        for feature in data.get("features", []):
            props = feature.get("properties", {})
            geom = feature.get("geometry", {})
            coords = geom.get("coordinates")

            if not coords or len(coords) < 2:
                continue

            name = props.get("name") or props.get("city") or props.get("state") or "Unknown location"
            region_parts = [
                props.get("city") if props.get("city") != name else None,
                props.get("state"),
                props.get("country")
            ]
            details = ", ".join(p for p in region_parts if p)
            label = f"{name}, {details}" if details else name

            if label in seen_labels:
                continue
            seen_labels.add(label)

            results.append({
                "name": label,
                "coordinates": [float(coords[0]), float(coords[1])]
            })

        return jsonify(results[:5])

    except Exception as e:
        print("SEARCH EXCEPTION:", repr(e))
        return jsonify({"error": "Could not search for this place."}), 500


# ============================================================
# REVERSE GEOCODE LIVE LOCATION (PHOTON)
# ============================================================

@app.route("/api/reverse-geocode", methods=["GET"])
def reverse_geocode():
    try:
        lat = float(request.args.get("lat"))
        lon = float(request.args.get("lon"))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid lat and lon are required."}), 400

    url = "https://photon.komoot.io/reverse"
    params = {"lat": lat, "lon": lon, "limit": 1, "lang": "en"}
    headers = {"User-Agent": "EcoGlobalRoute/1.0 (student project)"}

    try:
        resp = requests.get(url, params=params, headers=headers, timeout=15)
        if resp.status_code != 200:
            return jsonify({"name": f"{lat:.4f}, {lon:.4f}", "coordinates": [lon, lat]})

        features = resp.json().get("features", [])
        if not features:
            return jsonify({"name": f"{lat:.4f}, {lon:.4f}", "coordinates": [lon, lat]})

        props = features[0].get("properties", {})
        name = (
            props.get("name")
            or props.get("street")
            or props.get("district")
            or props.get("city")
            or "Current Location"
        )
        extra = ", ".join(p for p in [
            props.get("city") if props.get("city") != name else None,
            props.get("state"),
            props.get("country")
        ] if p)
        label = f"{name}, {extra}" if extra else name

        return jsonify({"name": label, "coordinates": [lon, lat]})
    except Exception as e:
        print("REVERSE GEOCODE ERROR:", repr(e))
        return jsonify({"name": f"{lat:.4f}, {lon:.4f}", "coordinates": [lon, lat]})


# ============================================================
# DESTINATION INFORMATION (WIKIPEDIA)
# ============================================================

@app.route("/api/destination", methods=["GET"])
def destination_info():
    raw_place = request.args.get("place", "").strip()

    if not raw_place:
        return jsonify({"found": False, "message": "No destination provided."}), 400

    parts = [p.strip() for p in raw_place.split(",") if p.strip()]
    short_place = parts[0] if parts else raw_place

    region_map = {
        "ut": "Uttarakhand",
        "up": "Uttar Pradesh",
        "hp": "Himachal Pradesh",
        "rj": "Rajasthan",
        "mp": "Madhya Pradesh",
        "mh": "Maharashtra",
        "dl": "Delhi",
        "uk": "Uttarakhand",
    }
    expanded_parts = [region_map.get(p.lower(), p) for p in parts[1:]]
    context_str = " ".join(expanded_parts)

    queries_to_try = []
    if short_place.lower() == "hardwar":
        queries_to_try.append("Haridwar city Uttarakhand India")
    if context_str:
        queries_to_try.append(f"{short_place} {context_str}")
    queries_to_try.append(f"{short_place} city")
    queries_to_try.append(short_place)

    non_place_tags = ("(video game)", "(film)", "(album)", "(song)", "(band)", "(disambiguation)", "disambiguation")
    place_hints = ("city", "town", "district", "uttarakhand", "india", "haridwar", "hardwar", "ganges", "ganga")

    headers = {"User-Agent": "EcoGlobalRoute/1.0 (student project)"}

    try:
        search_results = []
        for q in queries_to_try:
            resp = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": q,
                    "format": "json",
                    "utf8": 1,
                    "srlimit": 6,
                },
                headers=headers,
                timeout=15,
            )
            if resp.status_code == 200:
                items = resp.json().get("query", {}).get("search", [])
                if items:
                    search_results = items
                    break

        if not search_results:
            return jsonify({"found": False, "message": "No information found for this destination."})

        best_title = None
        best_score = -999
        for item in search_results:
            title_c = item.get("title", "")
            snippet_c = item.get("snippet", "").lower()
            t_lower = title_c.lower()
            score = 0

            if any(tag in t_lower for tag in non_place_tags):
                score -= 100
            if short_place.lower() in t_lower or "haridwar" in t_lower:
                score += 25
            if any(hint in t_lower or hint in snippet_c for hint in place_hints):
                score += 20

            if score > best_score:
                best_score = score
                best_title = title_c

        chosen_title = best_title or search_results[0]["title"]

        summary_url = (
            "https://en.wikipedia.org/api/rest_v1/page/summary/"
            + requests.utils.quote(chosen_title.replace(" ", "_"))
        )
        summary_response = requests.get(summary_url, headers=headers, timeout=15)
        if summary_response.status_code != 200:
            return jsonify({"found": False, "message": "Destination information is unavailable."})

        data = summary_response.json()

        if data.get("type") == "disambiguation" or any(tag in (data.get("title") or "").lower() for tag in non_place_tags):
            for item in search_results:
                alt_title = item.get("title", "")
                if alt_title and alt_title != chosen_title and not any(tag in alt_title.lower() for tag in non_place_tags):
                    alt_url = (
                        "https://en.wikipedia.org/api/rest_v1/page/summary/"
                        + requests.utils.quote(alt_title.replace(" ", "_"))
                    )
                    alt_resp = requests.get(alt_url, headers=headers, timeout=15)
                    if alt_resp.status_code == 200 and alt_resp.json().get("type") != "disambiguation":
                        data = alt_resp.json()
                        chosen_title = data.get("title", alt_title)
                        break

        description = data.get("extract", "No description available.")
        image = data["thumbnail"].get("source") if data.get("thumbnail") else None
        wikipedia_url = (
            data.get("content_urls", {}).get("desktop", {}).get("page")
            if data.get("content_urls")
            else None
        )

        return jsonify({
            "found": True,
            "title": data.get("title", chosen_title),
            "description": description,
            "image": image,
            "url": wikipedia_url,
        })

    except Exception as e:
        print("DESTINATION ERROR:", repr(e))
        return jsonify({"found": False, "message": "Could not load destination information."})


# ============================================================
# ROUTE CALCULATION
# ============================================================

def get_route_data(mode, start_coords, end_coords):
    if not ORS_API_KEY:
        return None

    url = f"https://api.heigit.org/openrouteservice/v2/directions/{mode}/geojson"
    headers = {
        "Authorization": ORS_API_KEY,
        "Content-Type": "application/json",
        "Accept": "application/json, application/geo+json"
    }
    body = {"coordinates": [start_coords, end_coords]}

    try:
        response = requests.post(url, json=body, headers=headers, timeout=90)

        if response.status_code != 200:
            print("ROUTE ERROR:", mode, response.status_code, response.text)
            return None

        data = response.json()
        features = data.get("features", [])
        if not features:
            return None

        feature = features[0]
        summary = feature.get("properties", {}).get("summary", {})
        distance_m = summary.get("distance")
        duration_s = summary.get("duration")

        if distance_m is None or duration_s is None:
            return None

        distance_km = distance_m / 1000
        duration_mins = duration_s / 60
        emission_factor = EMISSION_FACTORS.get(mode, 0)
        co2_g = distance_km * emission_factor

        return {
            "mode": mode,
            "name": MODE_NAMES.get(mode, mode),
            "distance_km": round(distance_km, 2),
            "duration_mins": round(duration_mins, 1),
            "co2_g": round(co2_g, 1),
            "geometry": feature.get("geometry", {})
        }

    except requests.exceptions.Timeout:
        print("Route timed out:", mode)
        return None
    except Exception as e:
        print("Route exception:", repr(e))
        return None


# ============================================================
# ROUTE API
# ============================================================

@app.route("/api/route", methods=["POST"])
def calculate_route():
    try:
        data = request.get_json(silent=True) or {}
        start = data.get("start")
        end = data.get("end")

        if not ORS_API_KEY:
            return jsonify({"error": "Route service is not configured. Set ORS_API_KEY."}), 503

        if not start or not end:
            return jsonify({"error": "Start and destination are required."}), 400

        modes = ["driving-car", "cycling-regular", "foot-walking"]
        routes = []

        for mode in modes:
            result = get_route_data(mode, start, end)
            if result:
                routes.append(result)

        if not routes:
            return jsonify({
                "error": "No routes could be calculated. Check terminal output for ORS status details."
            }), 502

        routes.sort(key=lambda route: route["co2_g"])
        return jsonify({"routes": routes})

    except Exception as e:
        print("ROUTE API ERROR:", repr(e))
        return jsonify({"error": "Route calculation failed."}), 500


# ============================================================
# EV CHARGING STATION FINDER (OPENSTREETMAP OVERPASS)
# ============================================================

@app.route("/api/ev-stations", methods=["POST"])
def find_ev_stations():
    data = request.get_json(silent=True) or {}
    try:
        lat = float(data.get("lat"))
        lon = float(data.get("lon"))
        radius = max(500, min(int(data.get("radius", 5000)), 15000))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid latitude and longitude are required."}), 400

    overpass_query = f"""
    [out:json][timeout:15];
    (
      node["amenity"="charging_station"](around:{radius},{lat},{lon});
      way["amenity"="charging_station"](around:{radius},{lat},{lon});
    );
    out center 25;
    """

    try:
        resp = requests.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": overpass_query},
            headers={"User-Agent": "EcoGlobalRoute/1.0"},
            timeout=18
        )
        resp.raise_for_status()
        elements = resp.json().get("elements", [])
    except Exception as exc:
        print("EV STATIONS ERROR:", repr(exc))
        return jsonify({"error": "Could not load nearby EV charging stations right now."}), 502

    stations = []
    for el in elements:
        tags = el.get("tags", {})
        s_lat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
        s_lon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
        if s_lat is None or s_lon is None:
            continue

        sockets = []
        for k, v in tags.items():
            if (
                k.startswith("socket:")
                and not k.endswith(":output")
                and not k.endswith(":current")
                and not k.endswith(":voltage")
                and str(v).lower() not in ("no", "0", "false")
            ):
                socket_name = k.replace("socket:", "").upper()
                power = tags.get(f"{k}:output", "")
                sockets.append(f"{socket_name} ({power})" if power else socket_name)

        stations.append({
            "name": tags.get("name") or tags.get("operator") or tags.get("brand") or "Public EV Charging Station",
            "operator": tags.get("operator") or tags.get("brand") or "Independent / Public",
            "lat": s_lat,
            "lon": s_lon,
            "sockets": ", ".join(sockets) if sockets else "Standard AC / DC",
            "hours": tags.get("opening_hours", "Hours not listed"),
            "fee": tags.get("fee", "Check on-site")
        })

    return jsonify({"count": len(stations), "stations": stations})


# ============================================================
# REAL-TIME TRIP COST & CO2 ESTIMATOR
# ============================================================

@app.route("/api/cost-estimate", methods=["POST"])
def estimate_trip_cost():
    data = request.get_json(silent=True) or {}
    try:
        distance_km = float(data.get("distance_km", 0))
        petrol_price = float(data.get("petrol_price", 102.12))
        ev_home_tariff = float(data.get("ev_home_tariff", 7.0))
        ev_public_tariff = float(data.get("ev_public_tariff", 20.0))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid numeric values for distance or tariffs."}), 400

    if distance_km <= 0:
        return jsonify({"error": "Distance must be greater than 0 km."}), 400
    if petrol_price < 0 or ev_home_tariff < 0 or ev_public_tariff < 0:
        return jsonify({"error": "Rates cannot be negative."}), 400

    petrol_car_litres = distance_km / 15.0
    petrol_car_cost = petrol_car_litres * petrol_price
    petrol_car_co2_kg = distance_km * 0.170

    bike_litres = distance_km / 45.0
    bike_cost = bike_litres * petrol_price
    bike_co2_kg = distance_km * 0.072

    ev_kwh = (distance_km / 6.0) * 1.10
    ev_home_cost = ev_kwh * ev_home_tariff
    ev_public_cost = ev_kwh * ev_public_tariff
    ev_co2_kg = ev_kwh * 0.675

    return jsonify({
        "distance_km": round(distance_km, 2),
        "modes": [
            {
                "mode": "Petrol Car",
                "cost_inr": round(petrol_car_cost, 2),
                "co2_kg": round(petrol_car_co2_kg, 2),
                "detail": f"{petrol_car_litres:.2f} L @ ₹{petrol_price:.2f}/L"
            },
            {
                "mode": "Petrol Motorbike",
                "cost_inr": round(bike_cost, 2),
                "co2_kg": round(bike_co2_kg, 2),
                "detail": f"{bike_litres:.2f} L @ ₹{petrol_price:.2f}/L"
            },
            {
                "mode": "Electric Car (Home Charge)",
                "cost_inr": round(ev_home_cost, 2),
                "co2_kg": round(ev_co2_kg, 2),
                "detail": f"{ev_kwh:.2f} kWh @ ₹{ev_home_tariff:.2f}/kWh"
            },
            {
                "mode": "Electric Car (Public DC)",
                "cost_inr": round(ev_public_cost, 2),
                "co2_kg": round(ev_co2_kg, 2),
                "detail": f"{ev_kwh:.2f} kWh @ ₹{ev_public_tariff:.2f}/kWh"
            }
        ],
        "max_savings_inr": round(max(0.0, petrol_car_cost - ev_home_cost), 2),
        "co2_saved_vs_car_kg": round(max(0.0, petrol_car_co2_kg - ev_co2_kg), 2)
    })


# ============================================================
# GEMINI AI TRAVEL ASSISTANT
# ============================================================

@app.route("/api/chat", methods=["POST"])
def chat_with_gemini():
    if not GEMINI_API_KEY:
        return jsonify({"error": "Gemini is not configured. Add GEMINI_API_KEY to your environment."}), 503

    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()
    history = data.get("history", [])
    if not message:
        return jsonify({"error": "Please enter a message."}), 400
    if len(message) > 2000:
        return jsonify({"error": "Please keep your message under 2,000 characters."}), 400

    safe_history = []
    if isinstance(history, list):
        for item in history[-8:]:
            if isinstance(item, dict) and item.get("role") in ("user", "model") and isinstance(item.get("content"), str):
                safe_history.append(f"{item['role'].upper()}: {item['content'][:1000]}")

    prompt = (
        "You are Eco Assistant inside Eco Global Route, a travel and sustainability application. "
        "Give concise, practical, age-appropriate answers about route choices, travel planning, "
        "and environmental awareness. Never invent live traffic, weather, schedules, or charging-station data. "
        "Explain that emissions and costs are estimates based on simplified factors, not exact measurements; "
        "distinguish direct tailpipe emissions from lifecycle emissions.\n\n"
        + "\n".join(safe_history) + "\nUSER: " + message
    )
    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
        answer = (response.text or "").strip()
        if not answer:
            return jsonify({"error": "Gemini returned an empty response. Please try again."}), 502
        return jsonify({"reply": answer})
    except Exception as exc:
        print("GEMINI ERROR:", type(exc).__name__, repr(exc))
        return jsonify({
            "error": f"Gemini error ({type(exc).__name__}): Check terminal output for details."
        }), 502


# ============================================================
# WEBSITE
# ============================================================

HTML_PAGE = """
<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Eco Global Route</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; font-family: Arial, sans-serif; background: #eef7f0; color: #17351f; }
header { background: #176b35; color: white; text-align: center; padding: 25px; }
header h1 { margin: 0; font-size: 32px; }
header p { margin: 8px 0 0; }
.container { max-width: 1200px; margin: auto; padding: 20px; }
.panel { background: white; padding: 20px; border-radius: 15px; box-shadow: 0 4px 15px rgba(0,0,0,0.08); margin-bottom: 20px; }
.search-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 15px; }
.search-box { position: relative; }
.start-label-row { display: flex; justify-content: space-between; align-items: center; margin-bottom: 7px; gap: 8px; }
.start-label-row label { margin: 0; }
.loc-btn { padding: 4px 10px; font-size: 12px; background: #e6f4ea; color: #176b35; border-radius: 6px; }
.loc-btn:hover { background: #d4ecdc; }
label { display: block; font-weight: bold; margin-bottom: 7px; }
input { width: 100%; padding: 13px; border: 2px solid #d7e5da; border-radius: 9px; font-size: 16px; }
.search-results { position: absolute; top: 76px; left: 0; width: 100%; background: white; z-index: 3000; box-shadow: 0 5px 15px rgba(0,0,0,0.15); border-radius: 8px; overflow: hidden; }
.result { padding: 12px; cursor: pointer; border-bottom: 1px solid #eee; }
.result:hover { background: #edf8ef; }
button { border: none; border-radius: 9px; padding: 13px 20px; font-size: 16px; font-weight: bold; cursor: pointer; }
#routeButton { margin-top: 15px; width: 100%; background: #176b35; color: white; }
#routeButton:hover { background: #0d5126; }
#clearButton { margin-top: 10px; width: 100%; background: #e2e9e4; }
#map { width: 100%; height: 550px; border-radius: 15px; margin-bottom: 20px; }
.status { background: white; padding: 15px; border-radius: 10px; margin-bottom: 15px; display: none; }
.destination { display: none; background: white; padding: 20px; border-radius: 15px; margin-bottom: 20px; box-shadow: 0 4px 15px rgba(0,0,0,0.08); }
.destination h2 { color: #176b35; }
.destination-content { display: flex; gap: 20px; }
.destination img { width: 220px; height: 160px; object-fit: cover; border-radius: 10px; }
.destination-description { line-height: 1.6; font-size: 16px; }
.eco-tip { margin-top: 20px; padding: 15px; background: #eef9f0; border-left: 5px solid #176b35; border-radius: 8px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 15px; }
.card { background: white; padding: 20px; border-radius: 15px; box-shadow: 0 4px 15px rgba(0,0,0,0.08); border-left: 5px solid #2d9b52; }
.card.best { background: #effff2; border-left: 5px solid #0b7a32; }
.co2 { font-size: 24px; font-weight: bold; margin-top: 15px; }
.best { color: #176b35; font-weight: bold; }
.extras-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-top: 20px; }
.rate-row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 12px; }
.rate-row label { font-size: 13px; margin-bottom: 4px; }
.rate-row input { padding: 8px; font-size: 14px; }
.action-row { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }
.btn-sm { padding: 9px 14px; font-size: 14px; color: white; }
.btn-green { background: #176b35; }
.btn-blue { background: #0b6fa4; }
.cost-table { width: 100%; border-collapse: collapse; font-size: 14px; margin-top: 8px; }
.cost-table th, .cost-table td { padding: 8px; border-bottom: 1px solid #e2ece5; text-align: left; }
.cost-table th { background: #eef9f0; }
.savings-banner { margin-top: 10px; padding: 10px 12px; background: #effff2; border-left: 4px solid #176b35; border-radius: 8px; font-size: 14px; }
.station-list { margin: 8px 0 0; padding-left: 18px; font-size: 14px; }
.station-list li { margin-bottom: 6px; }
.chat-panel { background:#fff; padding:20px; border-radius:15px; box-shadow:0 4px 15px rgba(0,0,0,.08); margin:20px 0; }
.chat-messages { height:280px; overflow-y:auto; padding:12px; background:#f5faf6; border:1px solid #dcebe0; border-radius:10px; margin:12px 0; }
.chat-message { max-width:88%; padding:10px 13px; border-radius:12px; margin:8px 0; line-height:1.45; white-space:pre-wrap; overflow-wrap:anywhere; }
.chat-message.user { background:#dff2e4; margin-left:auto; }
.chat-message.bot { background:#fff; border:1px solid #e1e9e3; margin-right:auto; }
.chat-controls { display:flex; gap:8px; }
.chat-controls input { flex:1; min-width:0; }
#chatSend { background:#176b35; color:white; }
.chat-note { color:#64756a; font-size:12px; margin-top:8px; }
@media(max-width:700px) {
    .search-grid, .extras-grid, .rate-row { grid-template-columns: 1fr; }
    .destination-content { flex-direction: column; }
    .destination img { width: 100%; height: 220px; }
    #map { height: 450px; }
}
</style>
</head>
<body>
<header>
<h1>🌱 Eco Global Route</h1>
<p>Carbon Detector & Eco-Friendly Route Planner</p>
</header>
<div class="container">
<div class="panel">
<div class="search-grid">
<div class="search-box">
<div class="start-label-row">
<label for="startInput">Starting Point</label>
<button type="button" class="loc-btn" onclick="useCurrentLocation(true)">📍 Use My Location</button>
</div>
<input id="startInput" placeholder="Search starting location..." autocomplete="off">
<div id="startResults" class="search-results"></div>
</div>
<div class="search-box">
<label for="endInput">Destination</label>
<input id="endInput" placeholder="Search destination..." autocomplete="off">
<div id="endResults" class="search-results"></div>
</div>
</div>
<button id="routeButton" onclick="calculateRoutes()">🌱 Calculate Eco Routes</button>
<button id="clearButton" onclick="clearAll()">Clear</button>
</div>
<div id="status" class="status"></div>
<div id="destination" class="destination">
<h2>🏛️ About Your Destination</h2>
<div class="destination-content">
<img id="destinationImage" style="display:none;">
<div>
<h2 id="destinationTitle"></h2>
<div id="destinationDescription" class="destination-description"></div>
</div>
</div>
<div class="eco-tip">
<strong>🌱 Eco Travel Tip</strong>
<p>Exploring destinations by walking, cycling, or other lower-emission transport options where practical can help reduce the environmental impact of your trip.</p>
</div>
<a id="destinationLink" target="_blank">Read more about this destination</a>
</div>
<div id="map"></div>
<div id="cards" class="cards"></div>

<div class="extras-grid">
<div class="panel">
<h2>₹ Real-Time Trip Cost & CO₂ Estimator</h2>
<p>Adjust fuel and electricity rates to compare estimated trip costs.</p>
<div class="rate-row">
<div>
<label for="petrolRate">Petrol (₹ / L)</label>
<input id="petrolRate" type="number" step="0.1" min="0" value="102.12">
</div>
<div>
<label for="homeEvRate">Home EV (₹ / kWh)</label>
<input id="homeEvRate" type="number" step="0.1" min="0" value="7.0">
</div>
<div>
<label for="publicEvRate">DC Fast (₹ / kWh)</label>
<input id="publicEvRate" type="number" step="0.1" min="0" value="20.0">
</div>
</div>
<div class="action-row">
<button type="button" class="btn-sm btn-green" onclick="refreshCostEstimate()">Update Cost Estimate</button>
</div>
<div id="costEstimatorOutput">Calculate a route to view estimated fuel and charging costs.</div>
</div>

<div class="panel">
<h2>🔌 EV Charging Station Finder</h2>
<p>Find public EV charging stations near your destination on the map.</p>
<div class="action-row">
<select id="evRadius" style="padding:9px; border:2px solid #d7e5da; border-radius:9px; font-size:14px;">
<option value="3000">Within 3 km</option>
<option value="5000" selected>Within 5 km</option>
<option value="10000">Within 10 km</option>
</select>
<button type="button" class="btn-sm btn-blue" onclick="loadNearbyEVStations()">Search EV Chargers</button>
</div>
<div id="evStationsList">Select a destination or calculate a route to search nearby EV chargers.</div>
</div>
</div>
</div>
<section class="chat-panel">
    <h2>🤖 Eco AI Travel Assistant</h2>
    <p>Ask about greener travel, carbon emissions, route choices, or sustainable transport.</p>
    <div id="chatMessages" class="chat-messages" aria-live="polite">
        <div class="chat-message bot">Hello! I’m Eco Assistant. Ask me how to make a journey more sustainable.</div>
    </div>
    <div class="chat-controls">
        <input id="chatInput" type="text" maxlength="2000" placeholder="Ask Eco Assistant..." autocomplete="off">
        <button id="chatSend" type="button">Send</button>
    </div>
    <div class="chat-note">AI responses can be inaccurate. Verify important travel information independently.</div>
</section>
<script>
const map = L.map("map").setView([28.6139, 77.2090], 5);
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors"
}).addTo(map);
let startCoords = null;
let endCoords = null;
let startMarker = null;
let endMarker = null;
let routeLines = [];
let evMarkersLayer = null;
let lastRouteDistanceKm = 0;
const chatHistory = [];

async function searchPlace(input, resultsBox, type) {
    const text = input.value.trim();
    if (text.length < 2) {
        resultsBox.innerHTML = "";
        return;
    }
    try {
        const response = await fetch("/api/search?text=" + encodeURIComponent(text));
        const results = await response.json();
        resultsBox.innerHTML = "";
        if (!response.ok) {
            const message = document.createElement("div");
            message.className = "result";
            message.textContent = results.error || "Place search is temporarily unavailable.";
            resultsBox.appendChild(message);
            return;
        }
        if (!Array.isArray(results) || results.length === 0) {
            const message = document.createElement("div");
            message.className = "result";
            message.textContent = "No places found. Try a more specific search.";
            resultsBox.appendChild(message);
            return;
        }
        results.forEach(place => {
            const item = document.createElement("div");
            item.className = "result";
            item.textContent = place.name;
            item.onclick = function() {
                input.value = place.name;
                resultsBox.innerHTML = "";
                const coords = place.coordinates;
                if (type === "start") {
                    startCoords = coords;
                    if (startMarker) map.removeLayer(startMarker);
                    startMarker = L.marker([coords[1], coords[0]]).addTo(map).bindPopup("Starting Point");
                } else {
                    endCoords = coords;
                    if (endMarker) map.removeLayer(endMarker);
                    endMarker = L.marker([coords[1], coords[0]]).addTo(map).bindPopup("Destination");
                    loadDestination(place.name);
                }
                map.setView([coords[1], coords[0]], 10);
            };
            resultsBox.appendChild(item);
        });
    } catch(error) {
        console.log(error);
    }
}

async function useCurrentLocation(showAlerts = false) {
    if (!navigator.geolocation) {
        if (showAlerts) showStatus("Geolocation is not supported by your browser.");
        return;
    }

    if (showAlerts) showStatus("Requesting your current location...");

    navigator.geolocation.getCurrentPosition(
        async (position) => {
            const lat = position.coords.latitude;
            const lon = position.coords.longitude;
            const coords = [lon, lat];

            startCoords = coords;
            if (startMarker) map.removeLayer(startMarker);
            startMarker = L.marker([lat, lon]).addTo(map).bindPopup("Starting Point (Current Location)");
            map.setView([lat, lon], 12);

            document.getElementById("startInput").value = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;

            try {
                const res = await fetch(`/api/reverse-geocode?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}`);
                const data = await res.json();
                if (res.ok && data.name) {
                    document.getElementById("startInput").value = data.name;
                }
            } catch (err) {
                console.log(err);
            }

            if (showAlerts) showStatus("Starting point set to your current location!");
        },
        (error) => {
            if (showAlerts) {
                if (error.code === error.PERMISSION_DENIED) {
                    showStatus("Location permission was denied. You can still type your starting point manually.");
                } else {
                    showStatus("Could not fetch your current location.");
                }
            }
        },
        { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 }
    );
}

let startTimer;
let endTimer;
document.getElementById("startInput").addEventListener("input", function() {
    clearTimeout(startTimer);
    startTimer = setTimeout(() => {
        searchPlace(this, document.getElementById("startResults"), "start");
    }, 650);
});
document.getElementById("endInput").addEventListener("input", function() {
    clearTimeout(endTimer);
    endTimer = setTimeout(() => {
        searchPlace(this, document.getElementById("endResults"), "end");
    }, 650);
});
async function loadDestination(place) {
    const box = document.getElementById("destination");
    box.style.display = "block";
    document.getElementById("destinationTitle").textContent = "Loading information...";
    document.getElementById("destinationDescription").textContent = "Finding facts about " + place + "...";
    try {
        const response = await fetch("/api/destination?place=" + encodeURIComponent(place));
        const data = await response.json();
        if (!data.found) {
            document.getElementById("destinationTitle").textContent = place;
            document.getElementById("destinationDescription").textContent = data.message;
            return;
        }
        document.getElementById("destinationTitle").textContent = data.title;
        document.getElementById("destinationDescription").textContent = data.description;
        const image = document.getElementById("destinationImage");
        if (data.image) {
            image.src = data.image;
            image.style.display = "block";
        } else {
            image.style.display = "none";
        }
        const link = document.getElementById("destinationLink");
        if (data.url) {
            link.href = data.url;
            link.style.display = "inline";
        } else {
            link.style.display = "none";
        }
    } catch(error) {
        console.log(error);
        document.getElementById("destinationDescription").textContent = "Destination information could not be loaded.";
    }
}
async function calculateRoutes() {
    if (!startCoords || !endCoords) {
        showStatus("Please select both locations from the search results.");
        return;
    }
    const button = document.getElementById("routeButton");
    button.disabled = true;
    button.textContent = "Calculating routes...";
    showStatus("Calculating routes. Please wait...");
    clearRoutes();
    document.getElementById("cards").innerHTML = "";
    try {
        const response = await fetch("/api/route", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ start: startCoords, end: endCoords })
        });
        const data = await response.json();
        if (!response.ok) {
            throw new Error(data.error || "Route calculation failed.");
        }
        const routes = data.routes || [];
        if (!routes.length) {
            throw new Error("No route was found.");
        }
        routes.forEach((route, index) => {
            drawRoute(route, index === 0);
        });
        showResults(routes);

        const primaryDistance = routes[0].distance_km;
        updateCostAndStations(primaryDistance);

        const bounds = L.latLngBounds([]);
        routes.forEach(route => {
            if (route.geometry && route.geometry.coordinates) {
                route.geometry.coordinates.forEach(coord => {
                    bounds.extend([coord[1], coord[0]]);
                });
            }
        });
        if (bounds.isValid()) {
            map.fitBounds(bounds, { padding: [30, 30] });
        }
        showStatus("Routes calculated successfully!");
    } catch(error) {
        showStatus(error.message);
    }
    button.disabled = false;
    button.textContent = "🌱 Calculate Eco Routes";
}
function drawRoute(route, best) {
    if (!route.geometry || !route.geometry.coordinates) return;
    const points = route.geometry.coordinates.map(coord => [coord[1], coord[0]]);
    const line = L.polyline(points, {
        weight: best ? 7 : 4,
        opacity: best ? 0.9 : 0.5,
        color: best ? "#176b35" : "#777777"
    }).addTo(map);
    line.bindPopup(route.name + "<br>" + route.distance_km + " km<br>" + formatCO2(route.co2_g));
    routeLines.push(line);
}
function showResults(routes) {
    const cards = document.getElementById("cards");
    cards.innerHTML = "";
    routes.forEach((route, index) => {
        const card = document.createElement("div");
        card.className = "card";
        if (index === 0) card.classList.add("best");
        card.innerHTML = `
            ${index === 0 ? '<div class="best">🌱 LOWEST CO₂</div>' : ''}
            <h2>${route.name}</h2>
            <p>Distance: <strong>${route.distance_km} km</strong></p>
            <p>Time: <strong>${formatTime(route.duration_mins)}</strong></p>
            <div class="co2">${formatCO2(route.co2_g)}</div>
        `;
        cards.appendChild(card);
    });
}
function updateCostAndStations(distanceKm) {
    lastRouteDistanceKm = Number(distanceKm) || 0;
    if (lastRouteDistanceKm > 0) {
        refreshCostEstimate();
    }
    if (endCoords) {
        loadNearbyEVStations();
    }
}
async function refreshCostEstimate() {
    const out = document.getElementById("costEstimatorOutput");
    if (!lastRouteDistanceKm || lastRouteDistanceKm <= 0) {
        out.textContent = "Calculate a route first to estimate trip costs.";
        return;
    }
    try {
        const response = await fetch("/api/cost-estimate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                distance_km: lastRouteDistanceKm,
                petrol_price: parseFloat(document.getElementById("petrolRate").value) || 0,
                ev_home_tariff: parseFloat(document.getElementById("homeEvRate").value) || 0,
                ev_public_tariff: parseFloat(document.getElementById("publicEvRate").value) || 0
            })
        });
        const data = await response.json();
        if (!response.ok) {
            out.textContent = data.error || "Could not calculate cost estimate.";
            return;
        }
        const rows = data.modes.map(m => `
            <tr>
                <td><strong>${m.mode}</strong><br><small>${m.detail}</small></td>
                <td><strong>₹${m.cost_inr.toFixed(2)}</strong></td>
                <td>${m.co2_kg.toFixed(2)} kg</td>
            </tr>
        `).join("");
        out.innerHTML = `
            <table class="cost-table">
                <thead><tr><th>Mode</th><th>Est. Cost</th><th>Est. CO₂</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
            <div class="savings-banner">
                <strong>Home EV vs. Petrol Car (${data.distance_km} km):</strong>
                Est. cost difference of <strong>₹${data.max_savings_inr.toFixed(2)}</strong> and tailpipe vs. grid CO₂ delta of <strong>${data.co2_saved_vs_car_kg.toFixed(2)} kg</strong>.
            </div>
        `;
    } catch (err) {
        console.log(err);
        out.textContent = "Cost estimator unavailable.";
    }
}
async function loadNearbyEVStations() {
    const listBox = document.getElementById("evStationsList");
    if (!endCoords) {
        listBox.textContent = "Please select a destination first.";
        return;
    }
    const radius = parseInt(document.getElementById("evRadius").value, 10) || 5000;
    listBox.textContent = "Searching OpenStreetMap for nearby EV charging stations...";
    try {
        const response = await fetch("/api/ev-stations", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ lat: endCoords[1], lon: endCoords[0], radius })
        });
        const data = await response.json();
        if (!response.ok) {
            listBox.textContent = data.error || "Could not load EV charging stations.";
            return;
        }
        if (evMarkersLayer) {
            map.removeLayer(evMarkersLayer);
        }
        evMarkersLayer = L.layerGroup().addTo(map);
        (data.stations || []).forEach(st => {
            L.circleMarker([st.lat, st.lon], {
                radius: 8,
                color: "#0b6fa4",
                fillColor: "#38bdf8",
                fillOpacity: 0.9
            })
            .bindPopup(`<strong>🔌 ${st.name}</strong><br>Operator: ${st.operator}<br>Sockets: ${st.sockets}<br>Hours: ${st.hours}`)
            .addTo(evMarkersLayer);
        });
        if (!data.count) {
            listBox.textContent = `No mapped EV charging stations found within ${(radius / 1000).toFixed(0)} km of destination.`;
            return;
        }
        const items = data.stations.slice(0, 5).map(st =>
            `<li><strong>${st.name}</strong> — ${st.sockets} <em>(${st.operator})</em></li>`
        ).join("");
        listBox.innerHTML = `<strong>Found ${data.count} station(s) (showing top ${Math.min(data.count, 5)}):</strong><ul class="station-list">${items}</ul>`;
    } catch (err) {
        console.log(err);
        listBox.textContent = "Could not fetch EV charging stations.";
    }
}
function formatCO2(grams) {
    if (grams < 1000) return grams.toFixed(1) + " g CO₂";
    return (grams / 1000).toFixed(2) + " kg CO₂";
}
function formatTime(minutes) {
    if (minutes < 60) return Math.round(minutes) + " min";
    const hours = Math.floor(minutes / 60);
    const mins = Math.round(minutes % 60);
    return hours + " hr " + mins + " min";
}
function showStatus(message) {
    const status = document.getElementById("status");
    status.style.display = "block";
    status.textContent = message;
}
function clearRoutes() {
    routeLines.forEach(line => map.removeLayer(line));
    routeLines = [];
}
function clearAll() {
    startCoords = null;
    endCoords = null;
    lastRouteDistanceKm = 0;
    clearRoutes();
    if (evMarkersLayer) { map.removeLayer(evMarkersLayer); evMarkersLayer = null; }
    if (startMarker) { map.removeLayer(startMarker); startMarker = null; }
    if (endMarker) { map.removeLayer(endMarker); endMarker = null; }
    document.getElementById("startInput").value = "";
    document.getElementById("endInput").value = "";
    document.getElementById("startResults").innerHTML = "";
    document.getElementById("endResults").innerHTML = "";
    document.getElementById("cards").innerHTML = "";
    document.getElementById("costEstimatorOutput").textContent = "Calculate a route to view estimated fuel and charging costs.";
    document.getElementById("evStationsList").textContent = "Select a destination or calculate a route to search nearby EV chargers.";
    document.getElementById("destination").style.display = "none";
    document.getElementById("status").style.display = "none";
    map.setView([28.6139, 77.2090], 5);
}
const chatInput = document.getElementById("chatInput");
const chatSend = document.getElementById("chatSend");
const chatMessages = document.getElementById("chatMessages");
function addChatMessage(text, who) {
    const item = document.createElement("div");
    item.className = "chat-message " + who;
    item.textContent = text;
    chatMessages.appendChild(item);
    chatMessages.scrollTop = chatMessages.scrollHeight;
}
async function sendChatMessage() {
    const message = chatInput.value.trim();
    if (!message || chatSend.disabled) return;
    addChatMessage(message, "user");
    chatInput.value = "";
    chatSend.disabled = true;
    chatSend.textContent = "Thinking...";
    const pending = document.createElement("div");
    pending.className = "chat-message bot";
    pending.textContent = "Eco Assistant is thinking...";
    chatMessages.appendChild(pending);
    chatMessages.scrollTop = chatMessages.scrollHeight;
    try {
        const response = await fetch("/api/chat", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({message, history: chatHistory})
        });
        const data = await response.json();
        pending.remove();
        if (!response.ok) throw new Error(data.error || "Chat request failed.");
        addChatMessage(data.reply, "bot");
        chatHistory.push({role:"user", content:message}, {role:"model", content:data.reply});
        if (chatHistory.length > 12) chatHistory.splice(0, chatHistory.length - 12);
    } catch (error) {
        pending.remove();
        addChatMessage(error.message || "The assistant is unavailable right now.", "bot");
    } finally {
        chatSend.disabled = false;
        chatSend.textContent = "Send";
        chatInput.focus();
    }
}
chatSend.addEventListener("click", sendChatMessage);
chatInput.addEventListener("keydown", event => { if (event.key === "Enter") sendChatMessage(); });
useCurrentLocation(false);
</script>
</body>
</html>
"""


# ============================================================
# START SERVER
# ============================================================

if __name__ == "__main__":
    print("Eco Global Route starting...")
    print("OpenRouteService key:", "configured" if ORS_API_KEY else "MISSING")
    print("Gemini key:", "configured" if GEMINI_API_KEY else "MISSING")
    print("Gemini model:", GEMINI_MODEL)
    app.run(
        debug=os.environ.get("FLASK_DEBUG", "false").lower() == "true",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000"))
    )
