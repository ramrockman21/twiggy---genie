"""Geography helpers: haversine distance + delivery ETA.

ETA = dish prep_minutes + travel time (distance-based), per the brief.
Travel assumes ~27 km/h average city speed, minimum 5 minutes.
"""
import math

CITY_CENTERS = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "chennai": (13.0827, 80.2707),
    "pune": (18.5204, 73.8567),
}

CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def city_center(city: str):
    return CITY_CENTERS.get((city or "").strip().lower(), CITY_CENTERS["bengaluru"])


def user_location(user: dict):
    """User's own lat/lng if set, else their city centre."""
    if user and user.get("lat") is not None and user.get("lng") is not None:
        return float(user["lat"]), float(user["lng"])
    return city_center((user or {}).get("city", "Bengaluru"))


def travel_minutes(restaurant: dict, user: dict) -> int:
    ulat, ulng = user_location(user)
    km = haversine_km(float(restaurant["lat"]), float(restaurant["lng"]), ulat, ulng)
    return max(5, round(km * 2.2))


def eta_minutes(restaurant: dict, user: dict, prep_minutes: int) -> int:
    return int(prep_minutes) + travel_minutes(restaurant, user)
