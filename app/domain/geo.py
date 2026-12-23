"""Geographic distance and delivery ETA calculations."""

import math

DELIVERY_SPEED_KMH = 20.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance in kilometers between two coordinates."""
    earth_radius_km = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * earth_radius_km * math.asin(math.sqrt(a))


def travel_minutes(
    user_lat: float,
    user_lng: float,
    rest_lat: float,
    rest_lng: float,
    speed_kmh: float = DELIVERY_SPEED_KMH,
) -> int:
    """Compute delivery travel time in minutes assuming 20 km/h speed."""
    dist_km = haversine_km(user_lat, user_lng, rest_lat, rest_lng)
    return max(1, round((dist_km / speed_kmh) * 60.0))


def dish_eta_minutes(prep_minutes: int, travel_mins: int) -> int:
    """Total delivery ETA = dish/order prep time + travel time."""
    return int(prep_minutes) + int(travel_mins)
