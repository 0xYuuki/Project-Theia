import json
from urllib.error import URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

from theia.errors import AssistantError


WMO_WEATHER = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Dense drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    80: "Rain showers",
    81: "Moderate rain showers",
    82: "Heavy rain showers",
    95: "Thunderstorm",
}


def _fetch_json(url, timeout=6):
    req = Request(url, headers={"User-Agent": "ProjectTheia/1.0"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except (OSError, URLError, ValueError, TimeoutError) as error:
        raise AssistantError("Couldn't reach the online lookup service. Check your connection.") from error


def _fetch_text(url, timeout=6):
    req = Request(url, headers={"User-Agent": "ProjectTheia/1.0"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace").strip()
    except (OSError, URLError, TimeoutError) as error:
        raise AssistantError("Couldn't reach the weather service. Check your connection.") from error


def weather_reply(city=""):
    clean_city = " ".join(city.split()).strip(" .?!")
    if not clean_city:
        summary = _fetch_text("https://wttr.in/?format=%l:+%C,+%t+(feels+like+%f),+wind+%w")
        if not summary or summary.startswith("<"):
            raise AssistantError("Couldn't determine local weather. Try 'weather in <city>'.")
        return f"Weather for {summary}."

    geo = _fetch_json(f"https://geocoding-api.open-meteo.com/v1/search?name={quote_plus(clean_city)}&count=1&language=en")
    results = geo.get("results") if isinstance(geo, dict) else None
    if not results:
        raise AssistantError(f"I couldn't find weather coordinates for “{clean_city}”.")
    place = results[0]
    lat, lon = place["latitude"], place["longitude"]
    label = place.get("name", clean_city)
    country = place.get("country")
    location = f"{label}, {country}" if country else label

    forecast = _fetch_json(
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
    )
    current = forecast.get("current") if isinstance(forecast, dict) else None
    if not isinstance(current, dict):
        raise AssistantError("Weather data was unavailable.")
    temp = current.get("temperature_2m")
    feels = current.get("apparent_temperature")
    wind = current.get("wind_speed_10m")
    code = current.get("weather_code")
    desc = WMO_WEATHER.get(code, "Current conditions")
    return f"Weather in {location}: {desc}, {temp}°C (feels like {feels}°C), wind {wind} km/h."


def web_search_reply(query):
    clean = " ".join(query.split()).strip(" .?!")
    if not clean:
        raise AssistantError("What would you like me to look up?")
    data = _fetch_json(
        f"https://api.duckduckgo.com/?q={quote_plus(clean)}&format=json&no_html=1&skip_disambig=1"
    )
    if not isinstance(data, dict):
        raise AssistantError("No web summary was returned.")
    for key in ("Answer", "AbstractText", "Definition"):
        val = (data.get(key) or "").strip()
        if val:
            return val
    topics = data.get("RelatedTopics") or []
    for item in topics:
        if isinstance(item, dict) and isinstance(item.get("Text"), str) and item["Text"].strip():
            return item["Text"].strip()
    return f"I couldn't find a direct instant summary for “{clean}”."
