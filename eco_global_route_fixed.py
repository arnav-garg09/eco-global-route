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

FALLBACK_CITIES = [
    ("New Delhi, Delhi, India", [77.2090, 28.6139]),
    ("Ghaziabad, Uttar Pradesh, India", [77.4538, 28.6692]),
    ("Haridwar, Uttarakhand, India", [78.1642, 29.9457]),
    ("Dehradun, Uttarakhand, India", [78.0322, 30.3165]),
    ("Rishikesh, Uttarakhand, India", [78.2676, 30.0869]),
    ("Noida, Uttar Pradesh, India", [77.3910, 28.5355]),
    ("Gurugram, Haryana, India", [77.0266, 28.4595]),
    ("Jaipur, Rajasthan, India", [75.7873, 26.9124]),
    ("Mumbai, Maharashtra, India", [72.8777, 19.0760]),
    ("Bengaluru, Karnataka, India", [77.5946, 12.9716]),
    ("Kolkata, West Bengal, India", [88.3639, 22.5726]),
    ("Chennai, Tamil Nadu, India", [80.2707, 13.0827]),
]


@app.route("/")
def home():
    return render_template_string(HTML_PAGE)


@app.route("/history")
def history_page():
    return render_template_string(HISTORY_HTML_PAGE)


# ============================================================
# SEARCH PLACES (PHOTON -> ORS GEOCODE -> LOCAL FALLBACK)
# ============================================================

@app.route("/api/search", methods=["GET"])
def search_place():
    text = request.args.get("text", "").strip()
    if not text:
        return jsonify({"error": "Please enter a place."}), 400

    headers = {"User-Agent": "EcoGlobalRoute/1.0 (https://eco-global-routes.onrender.com/)"}

    # 1. Try Photon
    try:
        resp = requests.get(
            "https://photon.komoot.io/api/",
            params={"q": text, "limit": 6, "lang": "en"},
            headers=headers,
            timeout=8,
        )
        if resp.status_code == 200:
            results = []
            seen = set()
            for feature in resp.json().get("features", []):
                props = feature.get("properties", {})
                coords = (feature.get("geometry") or {}).get("coordinates")
                if not coords or len(coords) < 2:
                    continue
                name = props.get("name") or props.get("city") or props.get("state") or "Unknown location"
                details = ", ".join(
                    p for p in [
                        props.get("city") if props.get("city") != name else None,
                        props.get("state"),
                        props.get("country"),
                    ] if p
                )
                label = f"{name}, {details}" if details else name
                if label not in seen:
                    seen.add(label)
                    results.append({"name": label, "coordinates": [float(coords[0]), float(coords[1])]})
            if results:
                return jsonify(results[:5])
        else:
            print("PHOTON NON-200:", resp.status_code)
    except Exception as exc:
        print("PHOTON EXCEPTION:", repr(exc))

    # 2. Try OpenRouteService Geocoding API if ORS_API_KEY is configured
    if ORS_API_KEY:
        try:
            ors_resp = requests.get(
                "https://api.openrouteservice.org/geocode/search",
                params={"api_key": ORS_API_KEY, "text": text, "size": 5},
                headers=headers,
                timeout=10,
            )
            if ors_resp.status_code == 200:
                ors_results = []
                for feat in ors_resp.json().get("features", []):
                    coords = (feat.get("geometry") or {}).get("coordinates")
                    label = (feat.get("properties") or {}).get("label")
                    if coords and len(coords) >= 2 and label:
                        ors_results.append({"name": label, "coordinates": [float(coords[0]), float(coords[1])]})
                if ors_results:
                    return jsonify(ors_results)
            else:
                print("ORS GEOCODE NON-200:", ors_resp.status_code, ors_resp.text[:200])
        except Exception as exc:
            print("ORS GEOCODE EXCEPTION:", repr(exc))

    # 3. Fallback to built-in major cities if external search is blocked/busy
    q_lower = text.lower()
    matched_local = [
        {"name": label, "coordinates": coords}
        for label, coords in FALLBACK_CITIES
        if q_lower in label.lower()
    ]
    if matched_local:
        return jsonify(matched_local[:5])

    return jsonify({"error": "Place search is busy. Please try again later."}), 502


# ============================================================
# REVERSE GEOCODE LIVE LOCATION (PHOTON -> LOCAL FALLBACK)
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
    headers = {"User-Agent": "EcoGlobalRoute/1.0 (https://eco-global-routes.onrender.com/)"}

    try:
        resp = requests.get(url, params=params, headers=headers, timeout=10)
        if resp.status_code == 200:
            features = resp.json().get("features", [])
            if features:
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
        "ut": "Uttarakhand", "up": "Uttar Pradesh", "hp": "Himachal Pradesh",
        "rj": "Rajasthan", "mp": "Madhya Pradesh", "mh": "Maharashtra",
        "dl": "Delhi", "uk": "Uttarakhand",
    }
    context_str = " ".join(region_map.get(p.lower(), p) for p in parts[1:])

    queries_to_try = []
    if short_place.lower() == "hardwar":
        queries_to_try.append("Haridwar city Uttarakhand India")
    if context_str:
        queries_to_try.append(f"{short_place} {context_str}")
    queries_to_try.extend([f"{short_place} city", short_place])

    non_place_tags = ("(video game)", "(film)", "(album)", "(song)", "(band)", "(disambiguation)", "disambiguation")
    place_hints = ("city", "town", "district", "uttarakhand", "india", "haridwar", "hardwar", "ganges", "ganga")
    headers = {"User-Agent": "EcoGlobalRoute/1.0 (https://eco-global-routes.onrender.com/)"}

    try:
        search_results = []
        for q in queries_to_try:
            resp = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query", "list": "search", "srsearch": q,
                    "format": "json", "utf8": 1, "srlimit": 6,
                },
                headers=headers,
                timeout=12,
            )
            if resp.status_code == 200:
                items = resp.json().get("query", {}).get("search", [])
                if items:
                    search_results = items
                    break

        if not search_results:
            return jsonify({
                "found": True,
                "title": short_place,
                "description": f"{raw_place} is a travel destination selected in Eco Global Route. Detailed encyclopedia summary is temporarily unavailable.",
                "image": None,
                "url": None,
            })

        best_title = search_results[0]["title"]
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

        summary_url = (
            "https://en.wikipedia.org/api/rest_v1/page/summary/"
            + requests.utils.quote(best_title.replace(" ", "_"))
        )
        summary_response = requests.get(summary_url, headers=headers, timeout=12)
        if summary_response.status_code != 200:
            return jsonify({
                "found": True,
                "title": best_title,
                "description": f"{raw_place} is your selected destination.",
                "image": None,
                "url": None,
            })

        data = summary_response.json()
        return jsonify({
            "found": True,
            "title": data.get("title", best_title),
            "description": data.get("extract", "No description available."),
            "image": data["thumbnail"].get("source") if data.get("thumbnail") else None,
            "url": (data.get("content_urls") or {}).get("desktop", {}).get("page"),
        })

    except Exception as exc:
        print("DESTINATION ERROR ON RENDER:", repr(exc))
        return jsonify({
            "found": True,
            "title": short_place,
            "description": f"{raw_place} is your selected destination.",
            "image": None,
            "url": None,
        })


# ============================================================
# ROUTE CALCULATION
# ============================================================

def get_route_data(mode, start_coords, end_coords):
    if not ORS_API_KEY:
        return None

    endpoints = [
        f"https://api.openrouteservice.org/v2/directions/{mode}/geojson",
        f"https://api.heigit.org/openrouteservice/v2/directions/{mode}/geojson",
    ]
    headers = {
        "Authorization": ORS_API_KEY,
        "Content-Type": "application/json",
        "Accept": "application/json, application/geo+json",
    }
    body = {"coordinates": [start_coords, end_coords]}

    for url in endpoints:
        try:
            response = requests.post(url, json=body, headers=headers, timeout=20)
            if response.status_code != 200:
                print("ROUTE ERROR:", url, mode, response.status_code, response.text[:200])
                continue

            data = response.json()
            features = data.get("features", [])
            if not features:
                continue

            feature = features[0]
            summary = feature.get("properties", {}).get("summary", {})
            distance_m = summary.get("distance")
            duration_s = summary.get("duration")

            if distance_m is None or duration_s is None:
                continue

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
                "geometry": feature.get("geometry", {}),
            }

        except requests.exceptions.Timeout:
            print("Route timed out:", url, mode)
        except Exception as e:
            print("Route exception:", url, mode, repr(e))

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
# WEBSITE - MAIN PLANNER PAGE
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
header { background: #176b35; color: white; text-align: center; padding: 22px 20px 18px; }
header h1 { margin: 0; font-size: 32px; }
header p { margin: 8px 0 0; }
.nav-bar { display: flex; justify-content: center; gap: 12px; margin-top: 14px; flex-wrap: wrap; }
.nav-link { text-decoration: none; color: white; background: rgba(255,255,255,0.16); padding: 8px 16px; border-radius: 999px; font-weight: bold; font-size: 14px; }
.nav-link:hover { background: rgba(255,255,255,0.28); }
.nav-link.active { background: white; color: #176b35; }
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
<nav class="nav-bar">
<a href="/" class="nav-link active">🗺️ Route Planner</a>
<a href="/history" class="nav-link">📜 Trip History & Carbon Audit (<span id="navHistoryCount">0</span>)</a>
</nav>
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
const HISTORY_STORAGE_KEY = "eco_trip_history_v1";

function getTripHistory() {
    try {
        const raw = localStorage.getItem(HISTORY_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
        return [];
    }
}

function updateNavHistoryBadge() {
    const badge = document.getElementById("navHistoryCount");
    if (badge) badge.textContent = getTripHistory().length;
}

function saveTripToHistory(routes, costData) {
    const startName = document.getElementById("startInput").value.trim() || "Selected Start";
    const endName = document.getElementById("endInput").value.trim() || "Selected Destination";
    const carRoute = routes.find(r => r.mode === "driving-car") || routes[0];
    const bikeRoute = routes.find(r => r.mode === "cycling-regular");
    const walkRoute = routes.find(r => r.mode === "foot-walking");

    const petrolRate = parseFloat(document.getElementById("petrolRate").value) || 102.12;
    const homeEvRate = parseFloat(document.getElementById("homeEvRate").value) || 7.0;
    const publicEvRate = parseFloat(document.getElementById("publicEvRate").value) || 20.0;

    const entry = {
        id: Date.now(),
        timestamp: new Date().toISOString(),
        startName,
        endName,
        startCoords,
        endCoords,
        distanceKm: carRoute.distance_km,
        durationMins: carRoute.duration_mins,
        carCo2Grams: carRoute.co2_g,
        bikeDurationMins: bikeRoute ? bikeRoute.duration_mins : null,
        walkDurationMins: walkRoute ? walkRoute.duration_mins : null,
        petrolPriceThatDay: petrolRate,
        homeEvRateThatDay: homeEvRate,
        publicEvRateThatDay: publicEvRate,
        costBreakdown: costData || null
    };

    const existing = getTripHistory();
    existing.unshift(entry);
    if (existing.length > 50) existing.length = 50;
    localStorage.setItem(HISTORY_STORAGE_KEY, JSON.stringify(existing));
    updateNavHistoryBadge();
}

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
let lastCalculatedRoutes = [];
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
            message.textContent = results.error || "Place search is busy. Please try again later.";
            resultsBox.appendChild(message);
            return;
        }
        if (!Array.isArray(results) || results.length === 0) {
            const message = document.createElement("div");
            message.className = "result";
            message.textContent = "Place search is busy. Please try again later.";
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
        resultsBox.innerHTML = "";
        const message = document.createElement("div");
        message.className = "result";
        message.textContent = "Place search is busy. Please try again later.";
        resultsBox.appendChild(message);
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
        const rawText = await response.text();
        let data;
        try {
            data = JSON.parse(rawText);
        } catch (parseErr) {
            throw new Error(`Server returned an unexpected response (HTTP ${response.status}). Please try again.`);
        }

        if (!response.ok) {
            throw new Error(data.error || "Route calculation failed.");
        }
        const routes = data.routes || [];
        if (!routes.length) {
            throw new Error("No route was found.");
        }
        lastCalculatedRoutes = routes;
        routes.forEach((route, index) => {
            drawRoute(route, index === 0);
        });
        showResults(routes);

        const carRoute = routes.find(r => r.mode === "driving-car") || routes[0];
        const costData = await updateCostAndStations(carRoute.distance_km);
        saveTripToHistory(routes, costData);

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
        showStatus("Routes calculated and saved to Trip History!");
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
async function updateCostAndStations(distanceKm) {
    lastRouteDistanceKm = Number(distanceKm) || 0;
    let costData = null;
    if (lastRouteDistanceKm > 0) {
        costData = await refreshCostEstimate();
    }
    if (endCoords) {
        loadNearbyEVStations();
    }
    return costData;
}
async function refreshCostEstimate() {
    const out = document.getElementById("costEstimatorOutput");
    if (!lastRouteDistanceKm || lastRouteDistanceKm <= 0) {
        out.textContent = "Calculate a route first to estimate trip costs.";
        return null;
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
            return null;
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
        return data;
    } catch (err) {
        console.log(err);
        out.textContent = "Cost estimator unavailable.";
        return null;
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
    lastCalculatedRoutes = [];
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
updateNavHistoryBadge();
useCurrentLocation(false);
</script>
</body>
</html>
"""


# ============================================================
# WEBSITE - TRIP HISTORY & CARBON AUDIT PAGE (/history)
# ============================================================

HISTORY_HTML_PAGE = """
<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Trip History & Carbon Audit - Eco Global Route</title>
<style>
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; font-family: Arial, sans-serif; background: #eef7f0; color: #17351f; }
header { background: #176b35; color: white; text-align: center; padding: 22px 20px 18px; }
header h1 { margin: 0; font-size: 32px; }
header p { margin: 8px 0 0; }
.nav-bar { display: flex; justify-content: center; gap: 12px; margin-top: 14px; flex-wrap: wrap; }
.nav-link { text-decoration: none; color: white; background: rgba(255,255,255,0.16); padding: 8px 16px; border-radius: 999px; font-weight: bold; font-size: 14px; }
.nav-link:hover { background: rgba(255,255,255,0.28); }
.nav-link.active { background: white; color: #176b35; }
.container { max-width: 1150px; margin: auto; padding: 20px; }
.panel { background: white; padding: 22px; border-radius: 15px; box-shadow: 0 4px 15px rgba(0,0,0,0.08); margin-bottom: 20px; }
.stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 15px; margin-bottom: 20px; }
.stat-card { background: white; padding: 18px; border-radius: 14px; box-shadow: 0 4px 15px rgba(0,0,0,0.07); border-top: 5px solid #176b35; }
.stat-card .label { font-size: 13px; color: #4b6352; font-weight: bold; text-transform: uppercase; }
.stat-card .val { font-size: 26px; font-weight: bold; margin-top: 6px; color: #17351f; }
.toolbar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; }
.rate-compare-box { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; background: #f2faf4; padding: 10px 14px; border-radius: 10px; border: 1px solid #cde4d3; }
.rate-compare-box input { width: 95px; padding: 7px 10px; border: 2px solid #c6dfd0; border-radius: 8px; font-size: 14px; font-weight: bold; }
button { border: none; border-radius: 9px; padding: 10px 16px; font-size: 14px; font-weight: bold; cursor: pointer; }
.btn-green { background: #176b35; color: white; }
.btn-outline { background: #e2e9e4; color: #17351f; }
.btn-danger { background: #fee2e2; color: #991b1b; }
.spotlight { border-left: 6px solid #0b7a32; background: linear-gradient(180deg, #ffffff 0%, #f4fbf6 100%); }
.route-title { font-size: 22px; font-weight: bold; color: #176b35; margin: 4px 0 8px; }
.meta-pills { display: flex; flex-wrap: wrap; gap: 10px; margin: 12px 0; }
.pill { background: #e6f4ea; color: #14532d; padding: 7px 12px; border-radius: 999px; font-size: 13px; font-weight: bold; }
.audit-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 14px; }
.audit-box { background: white; border: 1px solid #d8eadc; border-radius: 12px; padding: 15px; }
.audit-box h3 { margin: 0 0 10px; font-size: 16px; color: #176b35; }
.action-item { padding: 10px; border-radius: 8px; background: #f7fcf8; border-left: 4px solid #2d9b52; margin-bottom: 8px; font-size: 14px; line-height: 1.45; }
.action-item.best-choice { background: #effff2; border-left-color: #0b7a32; }
.history-card { border: 1px solid #dcebe0; border-radius: 12px; padding: 16px; margin-bottom: 12px; background: #fbfdfb; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
.history-card.selected { border: 2px solid #176b35; background: #f1faf3; }
.empty-state { text-align: center; padding: 45px 20px; }
@media(max-width:750px) {
    .audit-grid { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<header>
<h1>🌱 Eco Global Route</h1>
<p>Trip History & Personal Carbon Audit</p>
<nav class="nav-bar">
<a href="/" class="nav-link">🗺️ Route Planner</a>
<a href="/history" class="nav-link active">📜 Trip History & Carbon Audit</a>
</nav>
</header>

<div class="container">
<div class="toolbar panel">
<div class="rate-compare-box">
<label for="todayPetrolInput"><strong>Today's Petrol Price (₹/L):</strong></label>
<input id="todayPetrolInput" type="number" step="0.01" min="0" value="102.12">
<button type="button" class="btn-green" onclick="renderHistoryPage()">Compare vs. Today</button>
</div>
<div style="display:flex; gap:8px; flex-wrap:wrap;">
<button type="button" class="btn-outline" onclick="exportHistoryCSV()">⬇️ Export CSV Report</button>
<button type="button" class="btn-danger" onclick="clearTripHistory()">🗑️ Clear History</button>
</div>
</div>

<div id="summaryStats" class="stats-grid"></div>
<div id="lastTripSpotlight"></div>
<div id="allTripsSection"></div>
</div>

<script>
const HISTORY_STORAGE_KEY = "eco_trip_history_v1";
let selectedTripIndex = 0;

function getTripHistory() {
    try {
        const raw = localStorage.getItem(HISTORY_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
        return [];
    }
}

function formatTime(minutes) {
    if (minutes === null || minutes === undefined) return "N/A";
    if (minutes < 60) return Math.round(minutes) + " min";
    const hours = Math.floor(minutes / 60);
    const mins = Math.round(minutes % 60);
    return hours + " hr " + mins + " min";
}

function formatCO2(grams) {
    if (grams < 1000) return grams.toFixed(1) + " g CO₂";
    return (grams / 1000).toFixed(2) + " kg CO₂";
}

function formatDate(isoString) {
    try {
        const d = new Date(isoString);
        return d.toLocaleString(undefined, {
            year: "numeric", month: "short", day: "numeric",
            hour: "2-digit", minute: "2-digit"
        });
    } catch (e) {
        return isoString;
    }
}

function computeTripAudit(trip, todayPetrolRate) {
    const dist = Number(trip.distanceKm) || 0;
    const carCo2Kg = (Number(trip.carCo2Grams) || (dist * 170)) / 1000;
    const thatDayPetrol = Number(trip.petrolPriceThatDay) || 102.12;
    const homeEvRate = Number(trip.homeEvRateThatDay) || 7.0;
    const publicEvRate = Number(trip.publicEvRateThatDay) || 20.0;

    const litresUsed = dist / 15.0;
    const costThatDay = litresUsed * thatDayPetrol;
    const costToday = litresUsed * todayPetrolRate;
    const priceDiffPerL = todayPetrolRate - thatDayPetrol;
    const tripCostDiff = costToday - costThatDay;

    const evKwh = (dist / 6.0) * 1.10;
    const evCo2Kg = evKwh * 0.675;
    const evHomeCost = evKwh * homeEvRate;
    const evPublicCost = evKwh * publicEvRate;

    const bikeCo2Kg = dist * 0.072;
    const bikeCostThatDay = (dist / 45.0) * thatDayPetrol;

    const actions = [];

    if (dist <= 5) {
        actions.push({
            best: true,
            title: "Walk or Bicycle (0 g Direct Tailpipe CO₂)",
            desc: `Because this trip was only ${dist.toFixed(1)} km, walking or cycling would have avoided 100% of direct tailpipe emissions (${carCo2Kg.toFixed(2)} kg CO₂) and saved ₹${costThatDay.toFixed(2)} in fuel.`
        });
    } else if (dist <= 20) {
        actions.push({
            best: true,
            title: "Bicycle or E-Cycle Commute",
            desc: `At ${dist.toFixed(1)} km${trip.bikeDurationMins ? " (~" + formatTime(trip.bikeDurationMins) + ")" : ""}, cycling would have eliminated ${carCo2Kg.toFixed(2)} kg of tailpipe CO₂ and saved ₹${costThatDay.toFixed(2)}.`
        });
    } else {
        actions.push({
            best: true,
            title: "Electric Vehicle (Home-Charged) or Intercity Train/Bus",
            desc: `For a ${dist.toFixed(1)} km highway/intercity trip, driving a home-charged EV would have cut CO₂ from ${carCo2Kg.toFixed(2)} kg down to ${evCo2Kg.toFixed(2)} kg (saving ${(carCo2Kg - evCo2Kg).toFixed(2)} kg CO₂) and lowered energy cost from ₹${costThatDay.toFixed(2)} to ₹${evHomeCost.toFixed(2)} (saving ₹${(costThatDay - evHomeCost).toFixed(2)}).`
        });
    }

    actions.push({
        best: false,
        title: "Public DC Fast-Charged EV",
        desc: `Charging at a public DC fast charger (₹${publicEvRate.toFixed(2)}/kWh) would have cost ₹${evPublicCost.toFixed(2)} vs. ₹${costThatDay.toFixed(2)} in petrol, while still cutting emissions by ${(carCo2Kg - evCo2Kg).toFixed(2)} kg CO₂.`
    });

    actions.push({
        best: false,
        title: "Carpooling (3 Passengers) or Two-Wheeler",
        desc: `Sharing the car with 2 co-travelers cuts per-person emissions by ~67% (to ${(carCo2Kg / 3).toFixed(2)} kg CO₂/person). A solo motorbike would have emitted ${bikeCo2Kg.toFixed(2)} kg CO₂ at a fuel cost of ₹${bikeCostThatDay.toFixed(2)}.`
    });

    return {
        dist,
        carCo2Kg,
        litresUsed,
        thatDayPetrol,
        todayPetrolRate,
        costThatDay,
        costToday,
        priceDiffPerL,
        tripCostDiff,
        evCo2Kg,
        evHomeCost,
        actions
    };
}

function renderHistoryPage() {
    const trips = getTripHistory();
    const todayRate = parseFloat(document.getElementById("todayPetrolInput").value) || 102.12;
    const statsEl = document.getElementById("summaryStats");
    const spotlightEl = document.getElementById("lastTripSpotlight");
    const listEl = document.getElementById("allTripsSection");

    if (!trips.length) {
        statsEl.innerHTML = "";
        spotlightEl.innerHTML = `
            <div class="panel empty-state">
                <h2>No Trips Recorded Yet</h2>
                <p>Plan and calculate a route on the <strong>Route Planner</strong> page—your trip details, fuel prices, duration, and carbon audit will automatically appear here.</p>
                <a href="/" style="display:inline-block; margin-top:10px; padding:12px 20px; background:#176b35; color:white; text-decoration:none; border-radius:9px; font-weight:bold;">Go to Route Planner</a>
            </div>
        `;
        listEl.innerHTML = "";
        return;
    }

    if (selectedTripIndex >= trips.length) selectedTripIndex = 0;

    let totalKm = 0;
    let totalCarCo2Kg = 0;
    let totalPotentialEvCo2SavedKg = 0;

    trips.forEach(t => {
        const a = computeTripAudit(t, todayRate);
        totalKm += a.dist;
        totalCarCo2Kg += a.carCo2Kg;
        totalPotentialEvCo2SavedKg += Math.max(0, a.carCo2Kg - a.evCo2Kg);
    });

    statsEl.innerHTML = `
        <div class="stat-card"><div class="label">Total Logged Trips</div><div class="val">${trips.length}</div></div>
        <div class="stat-card"><div class="label">Total Distance Tracked</div><div class="val">${totalKm.toFixed(1)} km</div></div>
        <div class="stat-card"><div class="label">Car Baseline CO₂</div><div class="val">${totalCarCo2Kg.toFixed(2)} kg</div></div>
        <div class="stat-card"><div class="label">Max EV CO₂ Avoidable</div><div class="val" style="color:#176b35;">${totalPotentialEvCo2SavedKg.toFixed(2)} kg</div></div>
    `;

    const trip = trips[selectedTripIndex];
    const audit = computeTripAudit(trip, todayRate);

    let fuelComparisonText = "";
    if (Math.abs(audit.priceDiffPerL) < 0.01) {
        fuelComparisonText = `Petrol was <strong>₹${audit.thatDayPetrol.toFixed(2)}/L</strong> on that day—the <strong>exact same</strong> as today's rate (₹${audit.todayPetrolRate.toFixed(2)}/L), keeping the petrol trip cost unchanged at <strong>₹${audit.costThatDay.toFixed(2)}</strong>.`;
    } else if (audit.priceDiffPerL > 0) {
        fuelComparisonText = `Petrol was <strong>₹${audit.thatDayPetrol.toFixed(2)}/L</strong> on that day vs. <strong>₹${audit.todayPetrolRate.toFixed(2)}/L</strong> today (+₹${audit.priceDiffPerL.toFixed(2)}/L higher today). Taking this same petrol trip today would cost <strong>₹${audit.costToday.toFixed(2)}</strong> instead of <strong>₹${audit.costThatDay.toFixed(2)}</strong> (<strong>₹${audit.tripCostDiff.toFixed(2)} more</strong>).`;
    } else {
        fuelComparisonText = `Petrol was <strong>₹${audit.thatDayPetrol.toFixed(2)}/L</strong> on that day vs. <strong>₹${audit.todayPetrolRate.toFixed(2)}/L</strong> today (-₹${Math.abs(audit.priceDiffPerL).toFixed(2)}/L lower today). Taking this same petrol trip today would cost <strong>₹${audit.costToday.toFixed(2)}</strong> instead of <strong>₹${audit.costThatDay.toFixed(2)}</strong> (<strong>₹${Math.abs(audit.tripCostDiff).toFixed(2)} less</strong>).`;
    }

    const actionsHtml = audit.actions.map(act => `
        <div class="action-item ${act.best ? 'best-choice' : ''}">
            <strong>${act.best ? '🌟 Best Action: ' : '• '}${act.title}</strong><br>
            ${act.desc}
        </div>
    `).join("");

    spotlightEl.innerHTML = `
        <div class="panel spotlight">
            <div style="font-size:13px; font-weight:bold; color:#176b35; text-transform:uppercase;">
                ${selectedTripIndex === 0 ? "🕒 Most Recent Trip Audit" : "🔍 Selected Past Trip Audit"} • ${formatDate(trip.timestamp)}
            </div>
            <div class="route-title">${trip.startName} → ${trip.endName}</div>
            <div class="meta-pills">
                <span class="pill">📏 Distance: ${audit.dist.toFixed(2)} km</span>
                <span class="pill">⏱️ Car Duration: ${formatTime(trip.durationMins)}</span>
                ${trip.bikeDurationMins ? `<span class="pill">🚲 Bike Duration: ${formatTime(trip.bikeDurationMins)}</span>` : ""}
                <span class="pill">💨 Car CO₂ Emitted: ${formatCO2(trip.carCo2Grams)}</span>
                <span class="pill">⛽ Fuel Used (~15 km/L): ${audit.litresUsed.toFixed(2)} L</span>
            </div>

            <div class="audit-grid">
                <div class="audit-box">
                    <h3>⛽ Fuel Price & Trip Cost Comparison (Then vs. Today)</h3>
                    <p style="font-size:14px; line-height:1.55;">${fuelComparisonText}</p>
                    <ul style="font-size:14px; line-height:1.6; padding-left:18px; margin:8px 0 0;">
                        <li><strong>Cost on Trip Date:</strong> ₹${audit.costThatDay.toFixed(2)} (@ ₹${audit.thatDayPetrol.toFixed(2)}/L)</li>
                        <li><strong>Cost at Today's Rate:</strong> ₹${audit.costToday.toFixed(2)} (@ ₹${audit.todayPetrolRate.toFixed(2)}/L)</li>
                        <li><strong>Home-Charged EV Equivalent:</strong> ₹${audit.evHomeCost.toFixed(2)} (Saves ₹${Math.max(0, audit.costThatDay - audit.evHomeCost).toFixed(2)})</li>
                    </ul>
                </div>

                <div class="audit-box">
                    <h3>🌱 Actions That Could Have Avoided the Most CO₂</h3>
                    ${actionsHtml}
                </div>
            </div>
        </div>
    `;

    const cardsHtml = trips.map((t, idx) => `
        <div class="history-card ${idx === selectedTripIndex ? 'selected' : ''}">
            <div>
                <div style="font-size:12px; color:#526b59;">${formatDate(t.timestamp)} ${idx === 0 ? "• Latest" : ""}</div>
                <div style="font-size:17px; font-weight:bold; margin:3px 0;">${t.startName} → ${t.endName}</div>
                <div style="font-size:13px; color:#334e3b;">
                    ${Number(t.distanceKm).toFixed(2)} km • ${formatTime(t.durationMins)} • ${formatCO2(t.carCo2Grams)} • Petrol that day: ₹${Number(t.petrolPriceThatDay).toFixed(2)}/L
                </div>
            </div>
            <div style="display:flex; gap:8px;">
                <button type="button" class="btn-green" onclick="selectTrip(${idx})">Inspect Audit</button>
            </div>
        </div>
    `).join("");

    listEl.innerHTML = `
        <div class="panel">
            <h2>📚 All Saved Trips (${trips.length})</h2>
            <p style="font-size:14px; color:#4b6352;">Click <strong>Inspect Audit</strong> on any trip to view its full fuel-price comparison and carbon-avoidance breakdown.</p>
            ${cardsHtml}
        </div>
    `;
}

function selectTrip(index) {
    selectedTripIndex = index;
    renderHistoryPage();
    window.scrollTo({ top: 0, behavior: "smooth" });
}

function clearTripHistory() {
    if (!confirm("Are you sure you want to delete all saved trip history from this browser?")) return;
    localStorage.removeItem(HISTORY_STORAGE_KEY);
    selectedTripIndex = 0;
    renderHistoryPage();
}

function exportHistoryCSV() {
    const trips = getTripHistory();
    if (!trips.length) {
        alert("No trip history available to export.");
        return;
    }
    const todayRate = parseFloat(document.getElementById("todayPetrolInput").value) || 102.12;
    const headers = [
        "Date", "Start", "Destination", "Distance_km", "Car_Duration_mins",
        "Car_CO2_kg", "Petrol_Rate_That_Day_INR", "Today_Petrol_Rate_INR",
        "Petrol_Cost_That_Day_INR", "Petrol_Cost_Today_INR", "Home_EV_Cost_INR", "EV_CO2_Saved_kg"
    ];
    const rows = trips.map(t => {
        const a = computeTripAudit(t, todayRate);
        return [
            `"${t.timestamp}"`,
            `"${(t.startName || "").replace(/"/g, '""')}"`,
            `"${(t.endName || "").replace(/"/g, '""')}"`,
            a.dist.toFixed(2),
            t.durationMins,
            a.carCo2Kg.toFixed(2),
            a.thatDayPetrol.toFixed(2),
            a.todayPetrolRate.toFixed(2),
            a.costThatDay.toFixed(2),
            a.costToday.toFixed(2),
            a.evHomeCost.toFixed(2),
            Math.max(0, a.carCo2Kg - a.evCo2Kg).toFixed(2)
        ].join(",");
    });

    const csvContent = "data:text/csv;charset=utf-8," + [headers.join(","), ...rows].join("\\n");
    const encodedUri = encodeURI(csvContent);
    const link = document.createElement("a");
    link.setAttribute("href", encodedUri);
    link.setAttribute("download", "eco_global_route_trip_history.csv");
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
}

renderHistoryPage();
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
