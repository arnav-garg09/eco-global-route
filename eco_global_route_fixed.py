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
# SEARCH PLACES
# ============================================================

@app.route("/api/search", methods=["GET"])
def search_place():
    text = request.args.get("text", "").strip()

    if not text:
        return jsonify({"error": "Please enter a place."}), 400

    if not ORS_API_KEY:
        return jsonify({"error": "Location search is not configured. Set ORS_API_KEY."}), 503

    url = "https://api.heigit.org/pelias/v1/autocomplete"
    params = {
       
        "text": text,
        "size": 5
    }
    headers = {
        "Authorization": ORS_API_KEY,
        "Accept": "application/json"
    }

    try:
        response = requests.get(url, params=params, headers=headers, timeout=20)

        if response.status_code != 200:
            print("SEARCH ERROR:", response.status_code, response.text)
            return jsonify({
                "error": f"Place search failed ({response.status_code}). Check terminal for details."
            }), 502

        data = response.json()
        results = []

        for feature in data.get("features", []):
            properties = feature.get("properties", {})
            geometry = feature.get("geometry", {})
            coordinates = geometry.get("coordinates")

            if coordinates:
                results.append({
                    "name": properties.get("label", "Unknown location"),
                    "coordinates": coordinates
                })

        return jsonify(results)

    except Exception as e:
        print("SEARCH EXCEPTION:", repr(e))
        return jsonify({"error": "Could not search for this place."}), 500


# ============================================================
# DESTINATION INFORMATION (WIKIPEDIA)
# ============================================================

@app.route("/api/destination", methods=["GET"])
def destination_info():
    place = request.args.get("place", "").strip()

    if not place:
        return jsonify({"found": False, "message": "No destination provided."}), 400

    try:
        headers = {"User-Agent": "EcoGlobalRoute/1.0"}
        search_url = "https://en.wikipedia.org/w/api.php"
        search_params = {
            "action": "query",
            "list": "search",
            "srsearch": place,
            "format": "json",
            "utf8": 1,
            "srlimit": 1
        }

        search_response = requests.get(search_url, params=search_params, headers=headers, timeout=15)
        if search_response.status_code != 200:
            return jsonify({"found": False, "message": "Could not search for destination information."})

        search_data = search_response.json()
        search_results = search_data.get("query", {}).get("search", [])

        if not search_results:
            return jsonify({"found": False, "message": "No information found for this destination."})

        title = search_results[0]["title"]
        summary_url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + title.replace(" ", "_")

        summary_response = requests.get(summary_url, headers=headers, timeout=15)
        if summary_response.status_code != 200:
            return jsonify({"found": False, "message": "Destination information is unavailable."})

        data = summary_response.json()
        description = data.get("extract", "No description available.")
        image = data["thumbnail"].get("source") if data.get("thumbnail") else None
        wikipedia_url = (
            data.get("content_urls", {}).get("desktop", {}).get("page")
            if data.get("content_urls")
            else None
        )

        return jsonify({
            "found": True,
            "title": data.get("title", title),
            "description": description,
            "image": image,
            "url": wikipedia_url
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
        "Explain that emissions are estimates based on simplified factors, not exact measurements; "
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
* { box-sizing: border-box; }
body { margin: 0; font-family: Arial, sans-serif; background: #eef7f0; color: #17351f; }
header { background: #176b35; color: white; text-align: center; padding: 25px; }
header h1 { margin: 0; font-size: 32px; }
header p { margin: 8px 0 0; }
.container { max-width: 1200px; margin: auto; padding: 20px; }
.panel { background: white; padding: 20px; border-radius: 15px; box-shadow: 0 4px 15px rgba(0,0,0,0.08); margin-bottom: 20px; }
.search-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 15px; }
.search-box { position: relative; }
label { display: block; font-weight: bold; margin-bottom: 7px; }
input { width: 100%; padding: 13px; border: 2px solid #d7e5da; border-radius: 9px; font-size: 16px; }
.search-results { position: absolute; top: 70px; left: 0; width: 100%; background: white; z-index: 3000; box-shadow: 0 5px 15px rgba(0,0,0,0.15); border-radius: 8px; overflow: hidden; }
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
    .search-grid { grid-template-columns: 1fr; }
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
<label>Starting Point</label>
<input id="startInput" placeholder="Search starting location..." autocomplete="off">
<div id="startResults" class="search-results"></div>
</div>
<div class="search-box">
<label>Destination</label>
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
    clearRoutes();
    if (startMarker) { map.removeLayer(startMarker); startMarker = null; }
    if (endMarker) { map.removeLayer(endMarker); endMarker = null; }
    document.getElementById("startInput").value = "";
    document.getElementById("endInput").value = "";
    document.getElementById("startResults").innerHTML = "";
    document.getElementById("endResults").innerHTML = "";
    document.getElementById("cards").innerHTML = "";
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
